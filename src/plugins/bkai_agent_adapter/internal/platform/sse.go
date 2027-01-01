package platform

import (
	"bufio"
	"io"
	"net/http"
	"net/url"
	"path"
	"strings"
	"unicode/utf8"
)

// A legacy SSE server advertises a POST URL. Keep the credential scoped to
// the configured service, including when multiple services share a gateway.
func messageURL(base, advertised string) (string, error) {
	u, err := remote(base)
	if err != nil {
		return "", invalid
	}
	ref, err := url.Parse(advertised)
	if err != nil || advertised == "" || ref.User != nil || ref.Fragment != "" || strings.ContainsAny(ref.Path, "\\%") || strings.Contains("/"+ref.Path+"/", "/../") {
		return "", invalid
	}
	target := u.ResolveReference(ref)
	if !sameOrigin(target, u) {
		return "", invalid
	}
	root := path.Clean("/" + u.Path)
	dir := path.Dir(root)
	prefixes := []string{dir}
	if dir == "/" {
		prefixes = []string{"/messages", "/message"}
		if root != "/" {
			prefixes = append(prefixes, root)
		}
	}
	clean := path.Clean("/" + target.Path)
	for _, prefix := range prefixes {
		if clean == prefix || strings.HasPrefix(clean, prefix+"/") {
			return target.String(), nil
		}
	}
	return "", invalid
}
func (p *ModelProxy) relayLegacy(w http.ResponseWriter, src io.Reader, d destination) error {
	key, err := nonce()
	if err != nil {
		return err
	}
	local := "/messages/" + key
	defer p.posts.Delete(local)
	scan := bufio.NewScanner(src)
	scan.Buffer(make([]byte, 4096), (256<<10)+2)
	endpoint := false
	for scan.Scan() {
		line := scan.Text()
		if len(line) > 256<<10 || !utf8.ValidString(line) {
			return invalid
		}
		switch {
		case line == "":
			endpoint = false
		case strings.HasPrefix(line, "event:"):
			endpoint = strings.TrimSpace(line[6:]) == "endpoint"
		case endpoint && strings.HasPrefix(line, "data:"):
			target, e := messageURL(d.target, strings.TrimSpace(line[5:]))
			if e != nil {
				return e
			}
			post := d
			post.legacy = false
			post.target = target
			p.posts.Store(local, post)
			line = "data: " + local
		}
		if _, err = io.WriteString(w, line+"\n"); err != nil {
			return err
		}
		if f, ok := w.(http.Flusher); ok {
			f.Flush()
		}
	}
	return scan.Err()
}
