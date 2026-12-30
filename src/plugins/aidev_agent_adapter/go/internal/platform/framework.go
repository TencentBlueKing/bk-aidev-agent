package platform

import "strings"

func (s Snapshot) FrameworkPrompt(c Config, dir string) string {
	if c.IncludePrompt != nil && !*c.IncludePrompt {
		return ""
	}
	template := s.framework
	if template == "" {
		template = "当前会话文件目录为 {session_dir}。"
	}
	if c.Mounted {
		return strings.TrimSpace(strings.ReplaceAll(template, "{session_dir}", dir))
	}
	var lines []string
	for _, line := range strings.Split(template, "\n") {
		if !strings.Contains(line, "{session_dir}") {
			lines = append(lines, line)
		}
	}
	return strings.TrimSpace(strings.Join(lines, "\n"))
}

func applyFramework(body object, prompt string) {
	messages, _ := body["messages"].([]any)
	if len(messages) == 0 || prompt == "" {
		return
	}
	first, _ := messages[0].(object)
	if first["role"] == "system" || first["role"] == "developer" {
		switch content := first["content"].(type) {
		case string:
			first["content"] = prompt + "\n\n" + content
			return
		case []any:
			first["content"] = append([]any{object{"type": "text", "text": prompt}}, content...)
			return
		}
	}
	body["messages"] = append([]any{object{"role": "system", "content": prompt}}, messages...)
}
