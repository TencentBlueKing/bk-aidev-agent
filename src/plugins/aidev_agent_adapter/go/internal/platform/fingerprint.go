package platform

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"unicode/utf16"
)

// The original journal uses json.dumps(sort_keys=True) with ASCII escapes,
// including surrogate pairs. The exact separators enter the request hash.
func quote(b *strings.Builder, s string) {
	b.WriteByte('"')
	for _, r := range s {
		switch r {
		case '"', '\\':
			b.WriteByte('\\')
			b.WriteRune(r)
		case '\b':
			b.WriteString(`\b`)
		case '\f':
			b.WriteString(`\f`)
		case '\n':
			b.WriteString(`\n`)
		case '\r':
			b.WriteString(`\r`)
		case '\t':
			b.WriteString(`\t`)
		default:
			if r >= 32 && r < 127 {
				b.WriteRune(r)
			} else {
				for _, u := range utf16.Encode([]rune{r}) {
					fmt.Fprintf(b, `\u%04x`, u)
				}
			}
		}
	}
	b.WriteByte('"')
}

func encodeValue(b *strings.Builder, v any) error {
	switch x := v.(type) {
	case string:
		quote(b, x)
	case nil:
		b.WriteString("null")
	case bool:
		b.WriteString(strconv.FormatBool(x))
	case int, int64:
		fmt.Fprint(b, x)
	case json.Number:
		if !strings.ContainsAny(string(x), ".eE") {
			if x == "-0" {
				b.WriteByte('0')
			} else {
				b.WriteString(string(x))
			}
		} else {
			f, err := x.Float64()
			if err != nil {
				return err
			}
			return encodeValue(b, f)
		}
	case float64:
		mode := byte('f')
		if x != 0 && x < 1e-4 && x > -1e-4 || x >= 1e16 || x <= -1e16 {
			mode = 'e'
		}
		number := strconv.FormatFloat(x, mode, -1, 64)
		if mode == 'f' && !strings.Contains(number, ".") {
			number += ".0"
		}
		b.WriteString(number)
	case []string:
		if x == nil {
			return encodeValue(b, nil)
		}
		items := make([]any, len(x))
		for i, v := range x {
			items[i] = v
		}
		return encodeValue(b, items)
	case []any:
		b.WriteByte('[')
		for i, item := range x {
			if i > 0 {
				b.WriteString(", ")
			}
			if err := encodeValue(b, item); err != nil {
				return err
			}
		}
		b.WriteByte(']')
	case object:
		keys := make([]string, 0, len(x))
		for k := range x {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		b.WriteByte('{')
		for i, k := range keys {
			if i > 0 {
				b.WriteString(", ")
			}
			quote(b, k)
			b.WriteString(": ")
			if err := encodeValue(b, x[k]); err != nil {
				return err
			}
		}
		b.WriteByte('}')
	default:
		return invalid
	}
	return nil
}

func fingerprint(value any) (string, error) {
	var b strings.Builder
	if err := encodeValue(&b, value); err != nil {
		return "", err
	}
	return fmt.Sprintf("%x", sha256.Sum256([]byte(b.String()))), nil
}

// Skill identity is based on the extracted tree, not ZIP timestamps or compression.
func skillDigest(dir string) (string, error) {
	h := sha256.New()
	err := filepath.WalkDir(dir, func(p string, d fs.DirEntry, err error) error {
		if err != nil || p == dir {
			return err
		}
		info, err := d.Info()
		if err != nil {
			return err
		}
		rel, err := filepath.Rel(dir, p)
		if err != nil {
			return err
		}
		var checksum any
		if !info.IsDir() {
			if !info.Mode().IsRegular() {
				return invalid
			}
			f, err := os.Open(p)
			if err != nil {
				return err
			}
			defer f.Close()
			fileHash := sha256.New()
			if _, err = io.Copy(fileHash, f); err != nil {
				return err
			}
			checksum = fmt.Sprintf("%x", fileHash.Sum(nil))
		}
		var b strings.Builder
		if err = encodeValue(&b, []any{filepath.ToSlash(rel), checksum, int(info.Mode().Perm())}); err != nil {
			return err
		}
		io.WriteString(h, b.String())
		return nil
	})
	return fmt.Sprintf("%x", h.Sum(nil)), err
}

func (c Config) requestRevision(data info, text, model string, servers object, installed []installedSkill, dir string) (string, error) {
	native := c.Native
	if native == nil {
		native = object{}
	}
	mcp := object{}
	for _, s := range data.Servers {
		if _, ok := servers[s.Code]; !ok {
			continue
		}
		entry := object{"url": s.URL, "headers": object{}}
		if s.Credential == "blueapps" {
			entry["headers"] = object{"X-Bk-Tenant-Id": c.Tenant, "X-Bkapi-Authorization": "<redacted>"}
		}
		if s.Transport != "" {
			entry["transport"] = s.Transport
		}
		if s.Credential != "" {
			entry["credential_type"] = s.Credential
		}
		if s.All != nil && !*s.All {
			names := []string{}
			for _, tool := range s.Tools {
				if tool.Name != "" {
					names = append(names, tool.Name)
				}
			}
			entry["selected_tools"] = names
		}
		mcp[s.Code] = entry
	}
	fields := object{"renderer_version": 2, "agent_code": c.Agent, "version": c.Version, "tenant": c.Tenant, "engine": c.Engine, "framework_system_prompt": nil, "prompt": nil, "mcp": mcp, "native": native, "skills": []any{}}
	if c.Mounted && c.Engine == "openclaw" {
		fields["renderer_version"] = 3
	}
	if b := data.builtin; b != nil {
		fields["runtime_generation"] = b.generation
		fields["runtime_tools"] = b.tools
		fields["runtime_knowledge"] = b.options
		fields["knowledge_summary"] = b.summary
	}
	if data.Framework != nil {
		fields["framework_system_prompt"] = *data.Framework
	}
	if c.IncludePrompt == nil || *c.IncludePrompt {
		fields["prompt"] = text
	}
	switch c.Engine {
	case "hermes":
		fields["hermes_observer"] = hermesRevision()
		fields["hermes_mcp_schema"] = 2
		fields["hermes_config_schema"] = 4
	case "openclaw":
		fields["openclaw_models_schema"] = 1
	case "opencode":
		fields["opencode_config_schema"] = 4
	case "pi":
		fields["pi_mcp_schema"] = 2
		fields["pi_settings_schema"] = 2
		fields["pi_models_schema"] = 1
	default:
		return "", invalid
	}
	if len(installed) > 0 {
		var skills []any
		for _, s := range installed {
			digest, err := skillDigest(filepath.Join(dir, s.Code))
			if err != nil {
				return "", err
			}
			skills = append(skills, []any{s.ID, strings.TrimSpace(s.Version), s.Code, digest})
		}
		fields["volume_skills"] = skills
	}
	if model != "" {
		var provider any
		if c.Provider != "" {
			provider = c.Provider
		}
		fields["model"] = []any{provider, model}
		if f := data.Model["fallback_model"]; f != nil {
			if _, ok := f.(string); !ok {
				return "", invalid
			}
		}
		if fallback, _ := data.Model["fallback_model"].(string); fallback != "" && fallback != model {
			if !modelCode.MatchString(fallback) {
				return "", invalid
			}
			fields["fallback_model"] = fallback
		}
		opts := object{}
		if value := data.Model["temperature"]; value != nil {
			n, ok := value.(json.Number)
			f, err := n.Float64()
			if !ok || err != nil || f < 0 || f > 2 {
				return "", invalid
			}
			opts["temperature"] = f
		}
		if value := data.Model["max_tokens"]; value != nil {
			n, ok := value.(json.Number)
			i, err := n.Int64()
			if !ok || err != nil || i <= 0 {
				return "", invalid
			}
			opts["max_tokens"] = i
		}
		if len(opts) > 0 {
			fields["generation_options"] = opts
		}
	}
	if supportsVision(data) {
		fields["support_vision"] = true
	}
	for _, src := range []object{data.Model, data.PromptSetting} {
		fallback, _ := src["fallback_vision_model"].(string)
		if fallback = strings.TrimSpace(fallback); fallback != "" {
			if !modelCode.MatchString(fallback) {
				return "", invalid
			}
			fields["fallback_vision_model"] = fallback
			break
		}
	}
	return fingerprint(fields)
}

// RequestFingerprint uses the logical revision while keeping the Go renderer
// in its own directory, so switching back never overwrites a Python snapshot.
func (s Snapshot) RequestFingerprint(command []string, text string, images ...object) (string, error) {
	return s.ModelFingerprint(command, text, "", images...)
}
func (s Snapshot) ModelFingerprint(command []string, text, model string, images ...object) (string, error) {
	rev := s.requestRevision
	if rev == "" {
		rev = s.Revision
	}
	request := object{"command": command, "revision": rev, "text": text}
	if model != "" {
		request["session_model"] = model
	}
	if len(images) > 0 {
		items := make([]any, len(images))
		for i, item := range images {
			items[i] = item
		}
		request["images"] = items
	}
	return fingerprint(request)
}
