package acp

import (
	"aidev/adapter/internal/platform"
	"context"
	"encoding/base64"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"unicode/utf8"

	"golang.org/x/sys/unix"
)

const maxImageBytes = 10 << 20

var mimePattern = regexp.MustCompile("^image/[a-z0-9][a-z0-9.+-]{0,63}$")
var imageMimes = map[string]string{".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}

func NormalizeImages(raw []json.RawMessage) ([]object, error) {
	if len(raw) > 9 {
		return nil, invalid
	}
	var images []object
	seen := map[string]bool{}
	for _, item := range raw {
		var v object
		if json.Unmarshal(item, &v) != nil {
			return nil, invalid
		}
		path, _ := v["path"].(string)
		path = strings.TrimSpace(path)
		if path == "" || utf8.RuneCountInString(path) > 512 || strings.HasPrefix(path, "/") || strings.HasPrefix(path, "$") || strings.Contains(path, "\\") || strings.Contains(path, "://") || strings.HasPrefix(strings.ToLower(path), "data:") || hasControl(path) {
			return nil, invalid
		}
		for _, part := range strings.Split(path, "/") {
			if part == "." || part == ".." {
				return nil, invalid
			}
		}
		path = filepath.Clean(path)
		if seen[path] {
			continue
		}
		seen[path] = true
		name, isName := v["filename"].(string)
		mime, isMime := v["mime_type"].(string)
		if _, ok := v["filename"]; ok && !isName {
			return nil, invalid
		}
		if _, ok := v["mime_type"]; ok && !isMime {
			return nil, invalid
		}
		if hasControl(name) || utf8.RuneCountInString(name) > 256 || utf8.RuneCountInString(mime) > 128 {
			return nil, invalid
		}
		name = strings.TrimSpace(name)
		if name == "" {
			name = filepath.Base(path)
		}
		mime = strings.ToLower(strings.TrimSpace(mime))
		if mime != "" && !mimePattern.MatchString(mime) {
			return nil, invalid
		}
		images = append(images, object{"path": path, "filename": name, "mime_type": mime})
	}
	return images, nil
}
func hasControl(s string) bool {
	return strings.IndexFunc(s, func(r rune) bool { return r < 32 || r == 127 }) >= 0
}

func loadImage(root string, item object) (object, string) {
	path := item["path"].(string)
	mime := imageMimes[strings.ToLower(filepath.Ext(path))]
	if mime == "" {
		return nil, "INVALID_IMAGE_ATTACHMENT"
	}
	for _, allowed := range imageMimes {
		if item["mime_type"] == allowed {
			mime = allowed
			break
		}
	}
	// Open each component relative to the previous descriptor, without following
	// links or reopening validated names. Nonblocking avoids hanging on a FIFO.
	const flags = unix.O_RDONLY | unix.O_NOFOLLOW | unix.O_CLOEXEC
	fd, err := unix.Open(root, flags|unix.O_DIRECTORY, 0)
	if err != nil {
		return nil, "IMAGE_NOT_FOUND"
	}
	parts := strings.Split(path, "/")
	for i, part := range parts {
		if part == "" || part == "." || part == ".." {
			unix.Close(fd)
			return nil, "INVALID_IMAGE_ATTACHMENT"
		}
		mode := flags | unix.O_NONBLOCK
		if i < len(parts)-1 {
			mode |= unix.O_DIRECTORY
		}
		next, err := unix.Openat(fd, part, mode, 0)
		unix.Close(fd)
		if err != nil {
			return nil, "IMAGE_NOT_FOUND"
		}
		fd = next
	}
	f := os.NewFile(uintptr(fd), path)
	defer f.Close()
	stat, err := f.Stat()
	if err != nil || !stat.Mode().IsRegular() || stat.Sys().(*syscall.Stat_t).Nlink != 1 {
		return nil, "INVALID_IMAGE_ATTACHMENT"
	}
	if stat.Size() > maxImageBytes {
		return nil, "IMAGE_TOO_LARGE"
	}
	b, err := io.ReadAll(io.LimitReader(f, maxImageBytes+1))
	if err != nil || len(b) == 0 {
		return nil, "INVALID_IMAGE_ATTACHMENT"
	}
	if len(b) > maxImageBytes {
		return nil, "IMAGE_TOO_LARGE"
	}
	return object{"type": "image", "mimeType": mime, "data": base64.StdEncoding.EncodeToString(b)}, ""
}

func (t Turn) prompt(ctx context.Context, work string) ([]object, string) {
	blocks := []object{{"type": "text", "text": t.Text}}
	if len(t.Images) == 0 {
		return blocks, ""
	}
	if !t.Snapshot.SupportVision && !t.Snapshot.HasVisionFallback() {
		return nil, "VISION_UNAVAILABLE"
	}
	var loaded []platform.Image
	var hint strings.Builder
	hint.WriteString(t.Text + "\n\n用户本轮上传了以下图片（已随本轮消息提供）：")
	for _, item := range t.Images {
		block, code := loadImage(work, item)
		if code != "" {
			return nil, code
		}
		if !t.Snapshot.SupportVision {
			loaded = append(loaded, platform.Image{Filename: item["filename"].(string), Path: filepath.Join(work, item["path"].(string)), MIME: block["mimeType"].(string), Data: block["data"].(string)})
			continue
		}
		blocks = append(blocks, block)
		hint.WriteString("\n- " + filepath.Join(work, item["path"].(string)))
	}
	if len(loaded) > 0 {
		transcription, err := t.Snapshot.Transcribe(ctx, t.Text, loaded)
		if err != nil {
			return nil, "VISION_TRANSCRIPTION_FAILED"
		}
		blocks[0]["text"] = t.Text + "\n\n" + transcription
		return blocks, ""
	}
	blocks[0]["text"] = hint.String()
	return blocks, ""
}

// Only retry an explicitly rejected, unacknowledged attachment request. Use
// the bytes already validated for this turn, never reopen the workspace path.
func (t Turn) transcribedPrompt(ctx context.Context, work string, blocks []object) ([]object, string) {
	if !t.Snapshot.HasVisionFallback() || len(t.Images) == 0 || len(blocks) != len(t.Images)+1 {
		return nil, "VISION_UNAVAILABLE"
	}
	images := make([]platform.Image, len(t.Images))
	for i, item := range t.Images {
		block := blocks[i+1]
		images[i] = platform.Image{Filename: item["filename"].(string), Path: filepath.Join(work, item["path"].(string)), MIME: block["mimeType"].(string), Data: block["data"].(string)}
	}
	transcription, err := t.Snapshot.Transcribe(ctx, t.Text, images)
	if err != nil {
		return nil, "VISION_TRANSCRIPTION_FAILED"
	}
	text := blocks[0]["text"].(string)
	if pos := strings.LastIndex(text, "\n\n用户本轮上传了以下图片（已随本轮消息提供）："); pos >= 0 {
		text = text[:pos]
	}
	return []object{{"type": "text", "text": text + "\n\n" + transcription}}, ""
}
