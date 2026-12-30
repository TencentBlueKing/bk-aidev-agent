package acp

import (
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
)

var editID = regexp.MustCompile(`^edit-approval-[1-9][0-9]*$`)

// Hermes proposes a single file diff. Only a canonical, non-linked file
// below the active thread is eligible. This does not replace UID isolation.
func safeEdit(root, path string) bool {
	if !filepath.IsAbs(root) || root == "/" || filepath.Clean(path) != path || !strings.HasPrefix(path, root+"/") || strings.IndexFunc(path, func(r rune) bool { return r < 32 || r == ',' || r == '\\' }) >= 0 {
		return false
	}
	if resolved, e := filepath.EvalSymlinks(root); e != nil || resolved != root {
		return false
	}
	current := root
	for _, part := range strings.Split(path[len(root)+1:], "/") {
		lower := strings.ToLower(part)
		if strings.HasPrefix(part, ".") || strings.HasSuffix(lower, ".pem") || strings.HasSuffix(lower, ".key") {
			return false
		}
		switch lower {
		case "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "authorized_keys", "credentials", "agents.md", "soul.md", "hermes.md", "secrets.json", "credentials.json":
			return false
		}
		current = filepath.Join(current, part)
		st, e := os.Lstat(current)
		if e != nil {
			return current == path && os.IsNotExist(e)
		}
		if current == path {
			return st.Mode().IsRegular() && st.Sys().(*syscall.Stat_t).Nlink == 1
		}
		if !st.IsDir() {
			return false
		}
	}
	return false
}
func editMatches(root string, call object) bool {
	if call["kind"] != "edit" || call["status"] != "pending" || call["rawOutput"] != nil {
		return false
	}
	if v := call["locations"]; v != nil {
		if list, ok := v.([]any); !ok || len(list) != 0 {
			return false
		}
	}
	raw, _ := call["rawInput"].(object)
	args, _ := raw["arguments"].(object)
	blocks, _ := call["content"].([]any)
	if len(raw) != 2 || len(blocks) != 1 {
		return false
	}
	diff, _ := blocks[0].(object)
	path, _ := diff["path"].(string)
	text, ok := diff["newText"].(string)
	if !ok || diff["type"] != "diff" || args["path"] != path || !safeEdit(root, path) {
		return false
	}
	if raw["tool"] == "write_file" {
		return len(args) == 2 && args["content"] == text
	}
	if raw["tool"] != "patch" {
		return false
	}
	count := 1
	for k, v := range args {
		switch k {
		case "mode":
			if v != "replace" {
				return false
			}
		case "replace_all":
			all, ok := v.(bool)
			if !ok {
				return false
			}
			if all {
				count = -1
			}
		case "path", "old_string", "new_string":
		default:
			return false
		}
	}
	old, _ := args["old_string"].(string)
	replacement, ok := args["new_string"].(string)
	original, _ := diff["oldText"].(string)
	return ok && old != "" && strings.Contains(original, old) && strings.Replace(original, old, replacement, count) == text
}
func (c *connection) editOption(params object) string {
	if c.editContext == nil || c.editContext.Err() != nil || params["sessionId"] != c.editSession || c.editSession == "" {
		return ""
	}
	opts, _ := params["options"].([]any)
	var deny, allow int
	for _, raw := range opts {
		option, ok := raw.(object)
		if !ok {
			return ""
		}
		if option["optionId"] == "deny" {
			if option["kind"] != "reject_once" {
				return ""
			}
			deny++
		}
		if option["optionId"] == "allow_once" && option["kind"] == "allow_once" {
			allow++
		}
	}
	if deny != 1 {
		return ""
	}
	call, _ := params["toolCall"].(object)
	id, _ := call["toolCallId"].(string)
	if len(opts) == 2 && allow == 1 && editID.MatchString(id) && !c.usedEdits[id] && editMatches(c.editRoot, call) {
		c.usedEdits[id] = true
		return "allow_once"
	}
	return "deny"
}
