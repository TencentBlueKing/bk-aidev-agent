package platform

import (
	"bytes"
	"context"
	"encoding/json"
	"strings"
	"unicode/utf8"
)

type binding struct {
	generation int64
	tools      bool
	options    object
	summary    string
}

func labelPart(v any, n int) string {
	text, _ := v.(string)
	r := []rune(strings.Join(strings.Fields(text), " "))
	if len(r) > n {
		r = r[:n]
	}
	return string(r)
}
func runtimeBinding(data info) (*binding, error) {
	b := &binding{options: object{}, tools: data.Resources == nil}
	if json.Unmarshal(data.Generation, &b.generation) != nil || b.generation < 1 {
		return nil, invalid
	}
	ready := map[json.Number]bool{}
	for _, r := range data.Resources {
		if r["type"] == "tool" {
			b.tools = true
		}
		if id, ok := r["id"].(json.Number); ok && r["type"] == "knowledgebase" {
			ready[id] = true
		}
	}
	k := data.Knowledge
	items, ok := k["items"].([]any)
	if !ok && k["items"] != nil {
		return nil, invalid
	}
	ids := []any{}
	seen := map[json.Number]bool{}
	lines := []string{}
	left := 1024
	for _, raw := range items {
		item, ok := raw.(object)
		if !ok {
			return nil, invalid
		}
		if status, exists := item["status"]; exists && status != "ready" {
			continue
		}
		id, _ := item["id"].(json.Number)
		n, err := id.Int64()
		if err != nil || n <= 0 {
			return nil, invalid
		}
		if seen[id] || data.Resources != nil && !ready[id] {
			continue
		}
		seen[id] = true
		ids = append(ids, id)
		name := labelPart(item["name"], 64)
		if name == "" || left <= 0 {
			continue
		}
		if desc := labelPart(item["description"], 160); desc != "" {
			name += "：" + desc
		}
		var encoded bytes.Buffer
		encoder := json.NewEncoder(&encoded)
		encoder.SetEscapeHTML(false)
		_ = encoder.Encode(name)
		line := "- " + strings.TrimSuffix(encoded.String(), "\n")
		if utf8.RuneCountInString(line)+2 > left {
			lines = append(lines, "…")
			left = 0
			continue
		}
		lines = append(lines, line)
		left -= utf8.RuneCountInString(line) + 1
	}
	if len(ids) == 0 {
		return b, nil
	}
	b.summary = strings.Join(lines, "\n")
	model, _ := data.Model["llm_code"].(string)
	b.options = object{"knowledge_base_id": ids, "stream": false, "llm_code": model}
	for _, key := range strings.Fields("recall_channels rrf_weights retriever_code document_fragment_count knowledge_resource_fine_grained_score_type knowledge_resource_reject_threshold independent_query_mode origin polish rejection_message is_response_when_no_knowledgebase_match") {
		if k[key] != nil {
			b.options[key] = k[key]
		}
	}
	for _, key := range []string{"knowledge_template_id", "query_function"} {
		if present(k[key]) {
			b.options[key] = k[key]
		}
	}
	if present(k["scalar_expression"]) {
		b.options["filter"] = object{"scalar": []any{object{"expression": k["scalar_expression"]}}}
	}
	return b, nil
}
func validQuery(q string) bool {
	n := utf8.RuneCountInString(strings.TrimSpace(q))
	return n > 0 && n <= 4096
}
func (r *modelRoute) query(ctx context.Context, args object) (object, error) {
	q, _ := args["query"].(string)
	if len(args) != 1 || !validQuery(q) {
		return nil, invalid
	}
	params := object{"query": q}
	for k, v := range r.builtin.options {
		params[k] = v
	}
	data, err := r.postTool(ctx, knowledgePath, params)
	if err != nil {
		return nil, err
	}
	passages := []any{}
	sources := []object{}
	for _, k := range []string{"knowledge_content", "knowledge_qa_content"} {
		values, _ := data[k].([]any)
		passages = append(passages, values...)
	}
	refs, _ := data["reference_documents"].([]any)
	for _, raw := range refs {
		v, ok := raw.(object)
		if !ok {
			continue
		}
		if meta, ok := v["metadata"].(object); ok && len(meta) > 0 {
			v = meta
		}
		proj := object{}
		for _, k := range strings.Fields("title display_name file_name path preview_path document_uid") {
			if present(v[k]) {
				proj[k] = v[k]
			}
		}
		sources = append(sources, proj)
	}
	msg := ""
	if len(passages) == 0 && params["is_response_when_no_knowledgebase_match"] != true {
		msg, _ = params["rejection_message"].(string)
	}
	return object{"matched": len(passages) > 0, "passages": passages, "sources": sources, "rejection_message": msg}, nil
}
