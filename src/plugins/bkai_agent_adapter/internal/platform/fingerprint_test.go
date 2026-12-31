package platform

import (
	"context"
	"encoding/json"
	"net/http"
	"testing"
)

// Vectors computed with the Python adapter's sorted json.dumps inputs.
func TestPythonRequestFingerprint(t *testing.T) {
	cl := fixture(t, func(w http.ResponseWriter, r *http.Request) { respond(w, basic()) })
	cl.c.Engine = "opencode"
	s, err := cl.Sync(context.Background())
	must(t, err)
	if s.requestRevision != "ee315cba27eae6511df479dcd04dbc3431d6a6a180774fda14d9852a37026ba9" {
		t.Fatal("logical revision mismatch")
	}
	fp, err := s.RequestFingerprint(nil, "你好😀\n<&>")
	must(t, err)
	if fp != "a44abbbc84d532d0653fe5338e0af62ad493f9cf8b943a7b654a8a63ebf4300d" {
		t.Fatal("request mismatch")
	}
	other, err := s.RequestFingerprint([]string{"opencode", "acp"}, "你好😀\n<&>")
	must(t, err)
	if other == fp {
		t.Fatal("command not included")
	}
}

func TestPythonRevisionWithSkillsAndModel(t *testing.T) {
	dir := t.TempDir()
	must(t, unpack(archive(t, "pkg/SKILL.md", "pkg/sub/readme"), dir+"/demo", 1024))
	digest, err := skillDigest(dir + "/demo")
	must(t, err)
	if digest != "f27aa9d61444cdf4f6ad0864bebd9c4607a01da34a9182d9f9abc9c565e2046d" {
		t.Fatal("tree identity mismatch")
	}
	c := Config{Agent: "biz", Version: "draft", Tenant: "tenant", Engine: "opencode", Native: object{"threshold": json.Number("1e-5"), "large": json.Number("9007199254740993")}}
	all := false
	data := info{Model: object{"temperature": json.Number("1"), "max_tokens": json.Number("3"), "fallback_model": "fallback", "support_upload": object{"vision": true}}, Servers: []server{{Code: "docs", URL: "https://example.org", Transport: "http", All: &all}}}
	rev, err := c.requestRevision(data, "A\n\nB", "model", object{"docs": object{}}, []installedSkill{{42, "pin", "demo", "zip"}}, dir)
	must(t, err)
	if rev != "c00958031288a1b309f793fd46388661c8c84f01fde23e1240571c9792cbe430" {
		t.Fatal("revision mismatch")
	}
}
