package telemetry

import (
	"bytes"
	"net/http"
	"strings"
	"testing"
)

func nativeBatch() []byte {
	item := fixture()[0]
	item["name"] = "openclaw.model.call"
	item["kind"] = "CLIENT"
	item["status"] = "UNSET"
	item["attributes"] = record{"gen_ai.request.model": strings.Repeat("中", 140), "http.response.status_code": 200, "gen_ai.prompt": "private"}
	return encode([]record{item, fixture()[0]})
}
func TestEngineFieldsAndMalformedBatch(t *testing.T) {
	data := nativeBatch()
	batch, ok := engineRecords(data, false)
	if !ok || len(batch) != 1 || batch[0]["kind"] != "CLIENT" || batch[0]["status"] != "UNSET" {
		t.Fatal("span selection")
	}
	attrs := batch[0]["attributes"].(record)
	if len(attrs) != 3 || attrs["aidev.engine_code"] != "openclaw" || attrs["gen_ai.request.model"] != strings.Repeat("中", 128) || attrs["http.response.status_code"] != 200 || bytes.Contains(encode(batch), []byte("private")) {
		t.Fatal("attribute filtering")
	}
	for _, bad := range [][]byte{{0}, {10, 255}, {10, 2, 18, 128}, {9, 1}, append(data, 10, 5)} {
		if spans, ok := engineRecords(bad, false); ok || len(spans) != 0 {
			t.Fatal("partial or invalid batch")
		}
	}
}
func TestEngineSuppressionAndLimit(t *testing.T) {
	item := fixture()[0]
	item["name"] = "openclaw.tool.execution"
	for _, suppress := range []bool{true, false} {
		batch, ok := engineRecords(encode([]record{item}), suppress)
		if !ok || (len(batch) == 0) != suppress {
			t.Fatal("unexpected tool duplication")
		}
	}
	var large []record
	for i := 0; i < 257; i++ {
		large = append(large, item)
	}
	if rows, ok := engineRecords(encode(large), false); !ok || len(rows) != 256 {
		t.Fatal("unbounded batch")
	}
}
func TestEngineReceiverAuthorizationAndGeneration(t *testing.T) {
	r, err := ListenEngine(false)
	if err != nil {
		t.Fatal(err)
	}
	defer r.Close()
	url, key := r.Settings()
	got := make(chan []record, 5)
	deliver := func(batch []record) { got <- batch }
	r.Reset(deliver)
	post := func(auth string, body []byte, status int) {
		t.Helper()
		req, e := http.NewRequest("POST", url+"/v1/traces", bytes.NewReader(body))
		if e != nil {
			t.Fatal(e)
		}
		req.Header.Set("Authorization", auth)
		res, e := http.DefaultClient.Do(req)
		if e != nil {
			t.Fatal(e)
		}
		res.Body.Close()
		if res.StatusCode != status {
			t.Fatal(res.StatusCode)
		}
	}
	data := nativeBatch()
	post(key, data, 200)
	r.Own(fixture()[0]["trace_id"].(string))
	post("wrong", data, 401)
	post(key, []byte{10, 8}, 400)
	post(key, make([]byte, 1<<20+1), 413)
	if len(got) != 0 {
		t.Fatal("unowned or unauthorized")
	}
	post(key, data, 200)
	if len(got) != 1 || len(<-got) != 1 {
		t.Fatal("missing sampled trace")
	}
	r.Reset(deliver)
	post(key, data, 200)
	if len(got) != 0 {
		t.Fatal("old generation accepted")
	}
}
