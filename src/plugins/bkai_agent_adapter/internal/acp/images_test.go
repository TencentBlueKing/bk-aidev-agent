package acp

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestImageMetadata(t *testing.T) {
	for _, path := range []string{"../x.png", "a/./x.png", "/absolute", "https://example.org", "data:image/png", "$HOME/private", "a\\b", "a\nb", ""} {
		b, _ := json.Marshal(object{"path": path})
		if _, err := NormalizeImages([]json.RawMessage{b}); err == nil {
			t.Fatal("invalid image path accepted")
		}
	}
	for _, item := range []string{`{"path":"x.png","filename":null}`, `{"path":"x.png","mime_type":"text/html"}`, `{"path":"x.png","mime_type":1}`} {
		if _, err := NormalizeImages([]json.RawMessage{json.RawMessage(item)}); err == nil {
			t.Fatal("invalid image metadata accepted")
		}
	}
	if _, err := NormalizeImages(make([]json.RawMessage, 10)); err == nil {
		t.Fatal("count limit")
	}
	images, err := NormalizeImages([]json.RawMessage{json.RawMessage(`{"path":"dir//x.PNG","mime_type":" IMAGE/PNG "}`), json.RawMessage(`{"path":"dir/x.PNG"}`)})
	if err != nil || len(images) != 1 || images[0]["filename"] != "x.PNG" || images[0]["mime_type"] != "image/png" {
		t.Fatal("normalization mismatch")
	}
}

func TestImageFileBoundaries(t *testing.T) {
	root := t.TempDir()
	file := filepath.Join(root, "x.png")
	if err := os.WriteFile(file, nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(file, filepath.Join(root, "link.png")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(root, filepath.Join(root, "link")); err != nil {
		t.Fatal(err)
	}
	for name, want := range map[string]string{"x.png": "INVALID_IMAGE_ATTACHMENT", "link.png": "IMAGE_NOT_FOUND", "link/x.png": "IMAGE_NOT_FOUND", "x.txt": "INVALID_IMAGE_ATTACHMENT", "missing.jpg": "IMAGE_NOT_FOUND"} {
		if _, code := loadImage(root, object{"path": name}); code != want {
			t.Fatal(name, code)
		}
	}
	if err := os.Truncate(file, maxImageBytes+1); err != nil {
		t.Fatal(err)
	}
	if _, code := loadImage(root, object{"path": "x.png"}); code != "IMAGE_TOO_LARGE" {
		t.Fatal(code)
	}
}
func TestImageTurnUsesACPAndProtectsReplay(t *testing.T) {
	c, s, j := setup(t)
	s.SupportVision = true
	images, err := NormalizeImages([]json.RawMessage{json.RawMessage(`{"path":"x.png"}`)})
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(s.Path, "workspace", "x.png"), []byte("test"), 0600); err != nil {
		t.Fatal(err)
	}
	turn := Turn{Config: c, Snapshot: s, Journal: j, Run: "r", Thread: "t", Text: "image", Images: images}
	if ok, err := turn.Claim(); !ok || err != nil {
		t.Fatal("not claimed", err)
	}
	if err = turn.Execute(context.Background(), func() error { return nil }); err != nil {
		t.Fatal(err)
	}
	events, err := j.Replay("r", 0)
	if err != nil || len(events) == 0 || events[len(events)-1].Event["type"] != "RUN_FINISHED" {
		t.Fatal("image not dispatched")
	}
	b, _ := json.Marshal(events)
	if strings.Contains(string(b), "dGVzdA==") {
		t.Fatal("attachment leaked into journal")
	}
	turn.Images = nil
	if _, err = turn.Claim(); err == nil {
		t.Fatal("changed attachment accepted")
	}
}
func TestUnavailableVisionClosesBeforeDispatch(t *testing.T) {
	c, s, j := setup(t)
	turn := Turn{Config: c, Snapshot: s, Journal: j, Run: "r", Thread: "t", Text: "image", Images: []object{{"path": "x.png"}}}
	if _, err := turn.Claim(); err != nil {
		t.Fatal(err)
	}
	if err := turn.Execute(context.Background(), func() error { return nil }); err != nil {
		t.Fatal(err)
	}
	events, err := j.Replay("r", 0)
	if err != nil || len(events) != 2 || events[1].Event["code"] != "VISION_UNAVAILABLE" {
		t.Fatal("wrong failure")
	}
	if found, err := j.HasThread("t", "other"); err != nil || found {
		t.Fatal("dispatched before validation")
	}
}
