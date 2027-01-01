package acp

import (
	"aidev/adapter/internal/isolation"
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"aidev/adapter/internal/platform"
	"aidev/adapter/internal/protocol"
)

var piOversize = errors.New("Pi frame exceeds limit")
var piExited = errors.New("Pi RPC stream closed")

const maxPiLine = 16 << 20

var lostPiSession = errors.New("Pi session context cannot be recovered")

func piSessions(root string) string { return filepath.Join(root, "pi-runtime", "sessions") }
func piCommand(c platform.Config, s platform.Snapshot) ([]string, error) {
	dir := s.Environment["PI_CODING_AGENT_DIR"]
	if dir == "" || dir == s.Path {
		return nil, invalid
	}
	for _, d := range []string{filepath.Dir(piSessions(c.StateRoot())), piSessions(c.StateRoot())} {
		if err := os.Mkdir(d, 0700); err != nil && !os.IsExist(err) {
			return nil, err
		}
		if st, e := os.Lstat(d); e != nil || !st.IsDir() {
			return nil, invalid
		}
	}
	args := append([]string{}, c.Command...)
	if len(args) == 0 {
		args = []string{"pi"}
	}
	has := func(flag string) bool {
		for _, a := range args {
			if a == flag || strings.HasPrefix(a, flag+"=") {
				return true
			}
		}
		return false
	}
	if has("--session-dir") || has("--session") {
		return nil, invalid
	}
	if !has("--mode") {
		args = append(args, "--mode", "rpc")
	}
	if model := s.PiModel(); model != "" && !has("--model") {
		args = append(args, "--provider", "bkaidev", "--model", model)
	}
	if !has("--extension") {
		if !has("--no-extensions") {
			args = append(args, "--no-extensions")
		}
		args = append(args, "--extension", filepath.Join(dir, "aidev-context.js"))
	}
	base := s.Path
	if c.Mounted {
		base = c.AgentDir()
		if err := isolation.PrepareVolumeParent(filepath.Dir(piSessions(c.StateRoot()))); err != nil {
			return nil, err
		}
		if err := isolation.Writable(piSessions(c.StateRoot())); err != nil {
			return nil, err
		}
	}
	prompt := filepath.Join(base, "AGENTS.md")
	if st, e := os.Lstat(prompt); e == nil && st.Mode().IsRegular() && st.Size() > 0 {
		args = append(args, "--append-system-prompt", prompt)
	}
	if !has("--skill") && !has("--no-skills") {
		args = append(args, "--no-skills")
		skills := filepath.Join(base, "skills")
		if st, e := os.Lstat(skills); e == nil && st.IsDir() {
			files, e := os.ReadDir(skills)
			if e != nil {
				return nil, e
			}
			if len(files) > 0 {
				args = append(args, "--skill", skills)
			}
		}
	}
	return append(args, "--session-dir", piSessions(c.StateRoot())), nil
}

// Pi returns an absolute file name which may not yet exist on a new session.
// Reject links and ambiguous paths before recording or restoring the binding.
func ExistingPiSession(root, file string) bool { return validPiFile(root, file, true) }
func validPiFile(root, file string, existing bool) bool {
	dir := piSessions(root)
	if filepath.Clean(root) != root || !filepath.IsAbs(file) || filepath.Clean(file) != file || !strings.HasPrefix(file, dir+string(filepath.Separator)) {
		return false
	}
	current := string(filepath.Separator)
	for _, part := range strings.Split(strings.TrimPrefix(file, current), current) {
		current = filepath.Join(current, part)
		st, err := os.Lstat(current)
		if err != nil {
			return !existing && os.IsNotExist(err) && current == file
		}
		if current == file {
			return st.Mode().IsRegular() && st.Sys().(*syscall.Stat_t).Nlink == 1
		}
		if !st.IsDir() {
			return false
		}
	}
	return false
}

func (c *connection) piSend(kind string, params object) (string, error) {
	c.id++
	id := fmt.Sprintf("%032x", c.id)
	params["id"] = id
	params["type"] = kind
	return id, c.send(params)
}
func (c *connection) piRead() (object, error) {
	for c.output.Scan() {
		raw := c.output.Bytes()
		if len(raw) > maxPiLine {
			return nil, piOversize
		}
		if len(bytes.TrimSpace(raw)) == 0 {
			continue
		}
		var rec object
		dec := json.NewDecoder(bytes.NewReader(raw))
		dec.UseNumber()
		if !json.Valid(raw) || dec.Decode(&rec) != nil || rec == nil {
			continue
		}
		return rec, nil
	}
	if errors.Is(c.output.Err(), bufio.ErrTooLong) {
		return nil, piOversize
	}
	return nil, piExited
}
func (c *connection) piCall(kind string, params object) (object, error) {
	id, err := c.piSend(kind, params)
	if err != nil {
		return nil, err
	}
	for {
		rec, e := c.piRead()
		if e != nil {
			return nil, e
		}
		if rec["type"] != "response" || rec["id"] != id {
			continue
		}
		data, _ := rec["data"].(object)
		if rec["success"] != true || data["cancelled"] == true {
			return nil, invalid
		}
		return data, nil
	}
}
func (c *connection) piSelect(root, saved string, proxy *platform.ModelProxy) (string, error) {
	if c.piCurrent != "" {
		if saved != c.piCurrent || !ExistingPiSession(root, saved) {
			return "", lostPiSession
		}
		return saved, nil
	}
	if _, err := c.piCall("get_state", object{}); err != nil {
		return "", err
	}
	proxy.EndPiRegistration()
	rebuild := func(kind string, params object) error {
		proxy.BeginPiRegistration()
		defer proxy.EndPiRegistration()
		_, err := c.piCall(kind, params)
		return err
	}
	if saved != "" {
		if !ExistingPiSession(root, saved) {
			return "", lostPiSession
		}
		if e := rebuild("switch_session", object{"sessionPath": saved}); e != nil {
			return "", lostPiSession
		}
		return saved, nil
	}
	if e := rebuild("new_session", object{}); e != nil {
		return "", e
	}
	state, e := c.piCall("get_state", object{})
	if e != nil {
		return "", e
	}
	file, _ := state["sessionFile"].(string)
	if file != "" && !validPiFile(root, file, false) {
		return "", lostPiSession
	}
	return file, nil
}

func (c *connection) piPrompt(ctx context.Context, blocks []object, proxy *platform.ModelProxy, mapper *protocol.Mapper, appendEvents func([]protocol.Event) error, trace *TurnTrace) (string, string, error) {
	params := object{"message": blocks[0]["text"]}
	if len(blocks) > 1 {
		params["images"] = blocks[1:]
	}
	id, e := c.piSend("prompt", params)
	if e != nil {
		return "", "", e
	}
	c.prompting <- "pi"
	defer func() {
		select {
		case <-c.prompting:
		default:
		}
	}()
	reason := "end_turn"
	active := map[string]string{}
	seen := map[string]bool{}
	for {
		rec, e := c.piRead()
		if e != nil {
			return "", "", e
		}
		proxy.RedactReference(rec)
		kind, _ := rec["type"].(string)
		if ctx.Err() != nil && kind != "response" && kind != "message_end" && kind != "agent_end" && kind != "agent_settled" {
			continue
		}
		var u object
		switch kind {
		case "response":
			if rec["id"] != id {
				continue
			}
			if rec["success"] != true {
				return "", "pi_prompt_rejected", nil
			}
			data, _ := rec["data"].(object)
			if data["disposition"] == "handled" {
				return "end_turn", "", nil
			}
		case "message_update":
			update, _ := rec["assistantMessageEvent"].(object)
			delta, _ := update["delta"].(string)
			var event string
			switch update["type"] {
			case "text_delta":
				event = "agent_message_chunk"
			case "thinking_delta":
				event = "agent_thought_chunk"
			case "error":
				return "", "pi_model_error", nil
			default:
				continue
			}
			if delta != "" {
				u = object{"sessionUpdate": event, "content": object{"type": "text", "text": delta}}
			}
		case "tool_execution_start":
			source, _ := rec["toolCallId"].(string)
			source = strings.TrimSpace(source)
			if source == "" {
				source = fmt.Sprintf("tool-%d", len(seen)+1)
			}
			if seen[source] {
				continue
			}
			name, _ := rec["toolName"].(string)
			name = strings.TrimSpace(name)
			if name == "" {
				name = "tool"
			}
			args, _ := rec["args"].(object)
			if args == nil {
				args = object{}
			}
			trace.beginTool(source, name, proxy)
			trace.toolContent(source, args, nil)
			active[source] = name
			seen[source] = true
			u = object{"sessionUpdate": "tool_call", "toolCallId": source, "title": name, "status": "in_progress", "rawInput": args}
		case "tool_execution_update", "tool_execution_end":
			source, _ := rec["toolCallId"].(string)
			name, ok := active[source]
			if !ok {
				continue
			}
			status, output := "in_progress", rec["partialResult"]
			if kind == "tool_execution_end" {
				delete(active, source)
				status = "completed"
				if rec["isError"] == true {
					status = "failed"
				}
				trace.toolContent(source, nil, rec["result"])
				trace.endTool(source, status == "completed")
				output = rec["result"]
			}
			u = object{"sessionUpdate": "tool_call_update", "toolCallId": source, "title": name, "status": status, "rawOutput": output}
		case "message_end":
			msg, _ := rec["message"].(object)
			if msg["stopReason"] == "error" {
				return "", "pi_model_error", nil
			}
			if role, ok := msg["role"]; ok && role != "assistant" {
				continue
			}
			switch msg["stopReason"] {
			case "aborted":
				reason = "cancelled"
			case "length", "max_tokens":
				reason = "max_tokens"
			default:
				reason = "end_turn"
			}
		case "agent_end", "agent_settled":
			if reason == "cancelled" {
				return reason, "CANCELLED", nil
			}
			return reason, "", nil
		}
		if u != nil {
			events, err := mapper.Update(u)
			if err != nil {
				return "", "", mappingFailed
			}
			if len(events) > 0 {
				if err = appendEvents(events); err != nil {
					return "", "", err
				}
			}
		}
	}
}
