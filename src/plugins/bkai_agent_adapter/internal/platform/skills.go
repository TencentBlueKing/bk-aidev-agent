package platform

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/md5"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

var namePattern = regexp.MustCompile("^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$")

type skill struct {
	ID      int64  `json:"id"`
	Code    string `json:"skill_code"`
	Version string `json:"version"`
	URL     string `json:"download_url"`
	Archive string `json:"archive_base64"`
	MD5     string `json:"file_md5"`
}

func blocked(ip net.IP) bool {
	return ip.IsLoopback() || ip.IsLinkLocalUnicast() || ip.IsUnspecified() || ip.IsMulticast()
}
func remote(raw string) (*url.URL, error) {
	u, err := url.Parse(raw)
	if err != nil || u.User != nil || u.Hostname() == "" || u.Fragment != "" || (u.Scheme != "https" && u.Scheme != "http") {
		return nil, invalid
	}
	host := strings.ToLower(strings.TrimSuffix(u.Hostname(), "."))
	if host == "localhost" || strings.HasSuffix(host, ".localhost") || blocked(net.ParseIP(host)) {
		return nil, invalid
	}
	if p := u.Port(); p != "" {
		n, err := strconv.Atoi(p)
		if err != nil || n < 1 || n > 65535 {
			return nil, invalid
		}
	}
	return u, nil
}

func (cl *Client) download(ctx context.Context, raw string) ([]byte, error) {
	u, err := remote(raw)
	if err != nil || u.Scheme != "https" {
		return nil, invalid
	}
	if len(cl.c.Downloads) > 0 {
		allowed := false
		for _, entry := range append([]string{cl.c.Endpoint}, cl.c.Downloads...) {
			origin, err := url.Parse(entry)
			if err != nil {
				return nil, invalid
			}
			if sameOrigin(origin, u) {
				allowed = true
			}
		}
		if !allowed {
			return nil, invalid
		}
	}
	tr := remoteTransport()
	defer tr.CloseIdleConnections()
	client := http.Client{Transport: tr, Timeout: 60 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	return fetchArchive(ctx, &client, raw)
}

func fetchArchive(ctx context.Context, client *http.Client, raw string) ([]byte, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, raw, nil)
	if err != nil {
		return nil, invalid
	}
	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode/100 != 2 {
		return nil, invalid
	}
	return io.ReadAll(resp.Body)
}

type installedSkill struct {
	ID                           int64
	Version, Code, ArchiveDigest string
}

// Preserve the original Go renderer's positional format for existing directories.
func (s installedSkill) MarshalJSON() ([]byte, error) {
	return json.Marshal([]any{s.ID, s.Version, s.Code, s.ArchiveDigest})
}

func (cl *Client) install(ctx context.Context, dir string, bound []skill) ([]installedSkill, error) {
	byID := map[int64]skill{}
	for _, s := range bound {
		if !namePattern.MatchString(s.Code) {
			return nil, invalid
		}
		byID[s.ID] = s
	}
	if cl.c.SkillIDs != nil {
		bound = nil
		for _, id := range cl.c.SkillIDs {
			s, ok := byID[id]
			if !ok {
				return nil, invalid
			}
			bound = append(bound, s)
		}
	}
	seen := map[string]bool{}
	pins := 0
	var versions []installedSkill
	for _, s := range bound {
		if s.ID < 1 || seen[s.Code] {
			return nil, invalid
		}
		seen[s.Code] = true
		pin, ok := cl.c.Pins[s.ID]
		if ok {
			pins++
		}
		pin = strings.TrimSpace(pin)
		if cl.c.Source == "agent_info" {

			dest := filepath.Join(dir, s.Code)
			version, found, err := volumeSkill(ctx, cl.volume, dest, s.Code, pin)
			if err != nil {
				return nil, err
			}
			if found {
				digest, err := skillDigest(dest)
				if err != nil {
					return nil, err
				}
				versions = append(versions, installedSkill{s.ID, version, s.Code, digest})
				continue
			}
		}
		query := url.Values{"agent_version": {cl.c.Version}, "download": {"true"}, "download_mode": {"url"}}
		if pin != "" {
			query.Set("version", pin)
		}
		var detail skill
		if err := cl.request(ctx, fmt.Sprintf("/openapi/aidev/resource/v1/agents/skill/%d/", s.ID), query, &detail, false); err != nil {
			return nil, err
		}
		if detail.ID != s.ID || detail.Code != s.Code || pin != "" && pin != detail.Version {
			return nil, invalid
		}
		var data []byte
		var err error
		if strings.TrimSpace(detail.URL) != "" {
			data, err = cl.download(ctx, strings.TrimSpace(detail.URL))
		} else {
			data, err = base64.StdEncoding.Strict().DecodeString(detail.Archive)
		}
		// file_md5 is the platform's existing archive integrity field.
		if err != nil || !strings.EqualFold(fmt.Sprintf("%x", md5.Sum(data)), detail.MD5) {
			return nil, invalid
		}
		if err = unpack(data, filepath.Join(dir, s.Code), 400<<20); err != nil {
			return nil, err
		}
		versions = append(versions, installedSkill{s.ID, detail.Version, s.Code, fmt.Sprintf("%x", sha256.Sum256(data))})
	}
	if pins != len(cl.c.Pins) {
		return nil, invalid
	}
	return versions, nil
}

func unpack(data []byte, dir string, remaining int64) error {
	z, err := zip.NewReader(bytes.NewReader(data), int64(len(data)))
	if err != nil {
		return err
	}
	files := map[string]*zip.File{}
	prefix := ""
	for _, f := range z.File {
		if f.FileInfo().IsDir() {
			continue
		}
		p := path.Clean(f.Name)
		if len(files) >= 4096 || !f.Mode().IsRegular() || p != f.Name || p == "." || p == ".." || strings.HasPrefix(p, "../") || path.IsAbs(p) || strings.ContainsAny(p, "\\:\x00") || files[p] != nil || f.UncompressedSize64 > uint64(remaining) {
			return invalid
		}
		files[p] = f
		if strings.Count(p, "/") == 1 && path.Base(p) == "SKILL.md" {
			prefix = path.Dir(p) + "/"
		}
	}
	if files["SKILL.md"] != nil {
		prefix = ""
	} else if prefix == "" {
		return invalid
	}
	seen := map[string]bool{}
	for p, f := range files {
		if !strings.HasPrefix(p, prefix) {
			return invalid
		}
		rel := strings.TrimPrefix(p, prefix)
		key := strings.ToLower(rel)
		if seen[key] {
			return invalid
		}
		seen[key] = true
		r, err := f.Open()
		if err != nil {
			return err
		}
		content, err := io.ReadAll(io.LimitReader(r, remaining+1))
		r.Close()
		remaining -= int64(len(content))
		if err != nil || remaining < 0 || rel == "SKILL.md" && (!utf8.Valid(content) || len(bytes.TrimSpace(content)) == 0) {
			return invalid
		}
		target := filepath.Join(dir, rel)
		if err = os.MkdirAll(filepath.Dir(target), 0700); err != nil {
			return err
		}
		if err = os.WriteFile(target, content, 0600|f.Mode()&0100); err != nil {
			return err
		}
	}
	return nil
}

func remoteTransport() *http.Transport {
	// Resolve and connect to the same checked IP, retaining the original TLS host.
	return &http.Transport{DialContext: func(ctx context.Context, network, addr string) (net.Conn, error) {
		host, port, err := net.SplitHostPort(addr)
		if err != nil {
			return nil, err
		}
		ips, err := net.DefaultResolver.LookupIPAddr(ctx, host)
		if err != nil {
			return nil, err
		}
		for _, ip := range ips {
			if blocked(ip.IP) {
				return nil, invalid
			}
		}
		var lastErr error = invalid
		for _, ip := range ips {
			conn, err := (&net.Dialer{Timeout: 5 * time.Second}).DialContext(ctx, network, net.JoinHostPort(ip.String(), port))
			if err == nil {
				return conn, nil
			}
			lastErr = err
		}
		return nil, lastErr
	}}
}
