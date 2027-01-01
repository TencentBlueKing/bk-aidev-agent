package platform

import (
	"crypto/sha256"
	"database/sql"
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	_ "github.com/mattn/go-sqlite3"
)

// Match Hermes declared_conversation_scope against the bound ACP row, never
// learn the gateway key from the first caller. Read each generation afresh.
func (h *hermesHome) matchesSession(sid, hint string) bool {
	if sid == "" {
		return false
	}
	if !gatewayScope.MatchString(hint) {
		return hint == sid
	}
	path := filepath.Join(h.lock.Name(), "state.db")
	for _, suffix := range []string{"", "-wal", "-shm", "-journal"} {
		st, e := os.Lstat(path + suffix)
		if suffix != "" && os.IsNotExist(e) {
			continue
		}
		if e != nil || !st.Mode().IsRegular() {
			return false
		}
	}
	u := url.URL{Scheme: "file", Path: path, RawQuery: "mode=ro&_busy_timeout=150&_query_only=1"}
	db, e := sql.Open("sqlite3", u.String())
	if e != nil {
		return false
	}
	defer db.Close()
	tx, e := db.Begin()
	if e != nil {
		return false
	}
	defer tx.Rollback()
	var source, key, parent, config string
	e = tx.QueryRow(`SELECT source,coalesce(session_key,''),coalesce(parent_session_id,''),coalesce(model_config,'') FROM sessions WHERE id=?`, sid).Scan(&source, &key, &parent, &config)
	if e != nil || source != "acp" {
		return false
	}
	var metadata object
	if config != "" && json.Unmarshal([]byte(config), &metadata) != nil {
		return false
	}
	for _, field := range []string{"_branched_from", "_delegate_from"} {
		if marker := metadata[field]; marker != nil && (parent == "" || marker == parent) {
			return false
		}
	}
	key = strings.TrimSpace(key)
	if key == "" {
		return false
	}
	var generation int64
	e = tx.QueryRow("SELECT generation FROM conversation_generations WHERE source=? AND session_key=?", source, key).Scan(&generation)
	if e != nil && e != sql.ErrNoRows {
		return false
	}
	suffix := ""
	if generation > 0 {
		suffix = strconv.FormatInt(generation, 10)
	}
	digest := sha256.Sum256([]byte(source + "|" + key + "|" + suffix))
	return hint == fmt.Sprintf("gwk_%x", digest[:12])
}
