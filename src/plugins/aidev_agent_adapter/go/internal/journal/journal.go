// Package journal stores AG-UI event envelopes in the adapter's SQLite format.
package journal

import (
	"aidev/adapter/internal/isolation"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"golang.org/x/sys/unix"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"unicode/utf8"

	"aidev/adapter/internal/protocol"
	_ "github.com/mattn/go-sqlite3"
)

type Journal struct {
	db   *sql.DB
	lock *os.File
}

type Envelope struct {
	Run      string         `json:"runId"`
	Thread   string         `json:"threadId"`
	Sequence int64          `json:"sequence"`
	ID       string         `json:"eventId"`
	Event    protocol.Event `json:"event"`
}

var ErrIdentity = errors.New("journal identity mismatch")
var ErrCursor = errors.New("cursor outside event range")

func privateFile(dir *os.File, name string, lock bool) (*os.File, error) {
	fd, err := unix.Openat(int(dir.Fd()), name, unix.O_RDWR|unix.O_CREAT|unix.O_NOFOLLOW|unix.O_NONBLOCK|unix.O_CLOEXEC, 0600)
	if err != nil {
		return nil, err
	}
	f := os.NewFile(uintptr(fd), name)
	if lock {
		if err = syscall.Flock(fd, syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
			f.Close()
			return nil, err
		}
	}
	if err = isolation.Reclaim(f, false, 0600); err != nil {
		f.Close()
		return nil, err
	}
	s, err := f.Stat()
	if err == nil && (!s.Mode().IsRegular() || s.Sys().(*syscall.Stat_t).Nlink != 1 || int(s.Sys().(*syscall.Stat_t).Uid) != os.Geteuid()) {
		err = errors.New("unsafe journal file")
	}
	if err == nil {
		err = f.Chmod(0600)
	}
	if err != nil {
		f.Close()
		return nil, err
	}
	return f, nil
}

func Open(root, identity string) (*Journal, error) {
	dir, err := filepath.Abs(root)
	if err != nil {
		return nil, err
	}
	for p := dir; p != filepath.Dir(p); p = filepath.Dir(p) {
		s, err := os.Lstat(p)
		if os.IsNotExist(err) {
			continue
		}
		if err != nil {
			return nil, err
		}
		if !s.IsDir() {
			return nil, errors.New("unsafe journal directory")
		}
	}
	if err = os.MkdirAll(dir, 0700); err != nil {
		return nil, err
	}
	d, err := isolation.OpenDirectory(dir)
	if err != nil {
		return nil, err
	}
	defer d.Close()
	before, err := d.Stat()
	if err != nil || isolation.CheckOwner(before) != nil {
		return nil, isolation.ErrMigration
	}
	lock, err := privateFile(d, ".journal.lock", true)
	if err != nil {
		return nil, err
	}
	j := &Journal{lock: lock}
	ok := false
	defer func() {
		if !ok {
			j.Close()
		}
	}()
	if err = isolation.Reclaim(d, true, 0700); err != nil {
		return nil, err
	}
	s, err := d.Stat()
	if err != nil {
		return nil, err
	}
	if int(s.Sys().(*syscall.Stat_t).Uid) != os.Geteuid() {
		return nil, errors.New("unexpected journal owner")
	}
	if err = d.Chmod(0700); err != nil {
		return nil, err
	}
	path := filepath.Join(dir, "events.sqlite3")
	for _, suffix := range []string{"", "-wal", "-shm", "-journal"} {
		if suffix != "" {
			if _, err = os.Lstat(path + suffix); os.IsNotExist(err) {
				continue
			} else if err != nil {
				return nil, err
			}
		}
		f, err := privateFile(d, "events.sqlite3"+suffix, false)
		if err != nil {
			return nil, err
		}
		if err = f.Close(); err != nil {
			return nil, err
		}
	}
	uri := url.URL{Scheme: "file", Path: path, RawQuery: "_journal_mode=WAL&_synchronous=NORMAL&_busy_timeout=5000"}
	j.db, err = sql.Open("sqlite3", uri.String())
	if err != nil {
		return nil, err
	}
	j.db.SetMaxOpenConns(1)
	if err = j.transaction(func(tx *sql.Tx) error { return initialize(tx, identity) }); err != nil {
		return nil, err
	}
	ok = true
	return j, nil
}
func (j *Journal) Close() error {
	var err error
	if j.db != nil {
		err = j.db.Close()
	}
	if e := j.lock.Close(); err == nil {
		err = e
	}
	return err
}

func (j *Journal) transaction(fn func(*sql.Tx) error) error {
	tx, err := j.db.Begin()
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if err = fn(tx); err != nil {
		return err
	}
	return tx.Commit()
}

const schema = `
CREATE TABLE IF NOT EXISTS identity(value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS acp_sessions(thread TEXT PRIMARY KEY,remote_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs(run_id TEXT PRIMARY KEY,thread_id TEXT NOT NULL,fingerprint TEXT NOT NULL,
terminal INTEGER NOT NULL DEFAULT 0,dispatched INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS events(run_id TEXT NOT NULL,sequence INTEGER NOT NULL,payload TEXT NOT NULL,PRIMARY KEY(run_id,sequence));`

func initialize(tx *sql.Tx, identity string) error {
	if _, err := tx.Exec(schema); err != nil {
		return err
	}
	var saved string
	switch err := tx.QueryRow("SELECT value FROM identity").Scan(&saved); err {
	case sql.ErrNoRows:
		if _, err = tx.Exec("INSERT INTO identity VALUES (?)", identity); err != nil {
			return err
		}
	case nil:
		if saved != identity {
			return ErrIdentity
		}
	default:
		return err
	}
	var columns int
	if err := tx.QueryRow("SELECT count(*) FROM pragma_table_info('runs') WHERE name='dispatched'").Scan(&columns); err != nil {
		return err
	}
	if columns == 0 {
		if _, err := tx.Exec("ALTER TABLE runs ADD COLUMN dispatched INTEGER NOT NULL DEFAULT 1"); err != nil {
			return err
		}
	}
	if _, err := tx.Exec(`CREATE INDEX IF NOT EXISTS runs_thread ON runs(thread_id, dispatched);
 DELETE FROM acp_sessions WHERE thread IN (SELECT thread_id FROM runs WHERE dispatched=1 AND terminal=0)`); err != nil {
		return err
	}
	rows, err := tx.Query("SELECT run_id,thread_id FROM runs WHERE terminal=0")
	if err != nil {
		return err
	}
	defer rows.Close()
	var pending [][2]string
	for rows.Next() {
		var r [2]string
		if err = rows.Scan(&r[0], &r[1]); err != nil {
			return err
		}
		pending = append(pending, r)
	}
	if err = rows.Err(); err != nil {
		return err
	}
	for _, r := range pending {
		if err = abort(tx, r[0], r[1], "EXECUTION_UNKNOWN", "Adapter restarted; execution outcome unknown"); err != nil {
			return err
		}
	}
	return nil
}

func readEnvelope(rows *sql.Rows, run, thread string) (Envelope, error) {
	var e Envelope
	var seq int64
	var payload string
	if err := rows.Scan(&seq, &payload); err != nil {
		return e, err
	}
	decoder := json.NewDecoder(strings.NewReader(payload))
	decoder.UseNumber()
	if !json.Valid([]byte(payload)) || decoder.Decode(&e) != nil || e.Run != run || e.Thread != thread || e.Sequence != seq || e.ID != fmt.Sprintf("%s:%d", run, seq) || e.Event == nil {
		return Envelope{}, errors.New("invalid stored envelope")
	}
	return e, nil
}

func abort(tx *sql.Tx, run, thread, code, message string) error {
	rows, err := tx.Query("SELECT sequence,payload FROM events WHERE run_id=? ORDER BY sequence", run)
	if err != nil {
		return err
	}
	defer rows.Close()
	var events []protocol.Event
	for rows.Next() {
		e, err := readEnvelope(rows, run, thread)
		if err != nil {
			return err
		}
		events = append(events, e.Event)
	}
	if err = rows.Err(); err != nil {
		return err
	}
	tail, err := protocol.Abort(events, run, thread, code, message)
	if err != nil {
		return err
	}
	return appendEvents(tx, run, tail, true)
}

func validID(s string) bool {
	return s != "" && utf8.RuneCountInString(s) <= 200 && !strings.ContainsAny(s, "\r\n\x00")
}

// Claim atomically records the caller's canonical request fingerprint and start.
func (j *Journal) Claim(run, thread, fingerprint string, legacy ...string) (bool, error) {
	if !validID(run) || !validID(thread) {
		return false, errors.New("invalid run/thread id")
	}
	created := false
	err := j.transaction(func(tx *sql.Tx) error {
		var id, fp string
		err := tx.QueryRow("SELECT thread_id,fingerprint FROM runs WHERE run_id=?", run).Scan(&id, &fp)
		if err == nil {
			if id != thread || fp != fingerprint && (len(legacy) != 1 || fp != legacy[0]) {
				return errors.New("conflicting run")
			}
			return nil
		}
		if err != sql.ErrNoRows {
			return err
		}
		if _, err = tx.Exec("INSERT INTO runs(run_id,thread_id,fingerprint,dispatched) VALUES(?,?,?,0)", run, thread, fingerprint); err != nil {
			return err
		}
		created = true
		return appendEvents(tx, run, []protocol.Event{{"type": "RUN_STARTED", "threadId": thread, "runId": run}}, false)
	})
	return created && err == nil, err
}

func (j *Journal) Append(run string, events []protocol.Event, terminal bool) error {
	if len(events) == 0 {
		return errors.New("empty event batch")
	}
	return j.transaction(func(tx *sql.Tx) error { return appendEvents(tx, run, events, terminal) })
}

func appendEvents(tx *sql.Tx, run string, events []protocol.Event, terminal bool) error {
	var thread string
	var done bool
	var seq int64
	if err := tx.QueryRow("SELECT thread_id,terminal FROM runs WHERE run_id=?", run).Scan(&thread, &done); err != nil || done {
		return err
	}
	if err := tx.QueryRow("SELECT COALESCE(MAX(sequence),0) FROM events WHERE run_id=?", run).Scan(&seq); err != nil {
		return err
	}
	for _, e := range events {
		seq++
		b, err := json.Marshal(Envelope{run, thread, seq, fmt.Sprintf("%s:%d", run, seq), e})
		if err != nil {
			return err
		}
		if _, err = tx.Exec("INSERT INTO events VALUES(?,?,?)", run, seq, string(b)); err != nil {
			return err
		}
	}
	if terminal {
		_, err := tx.Exec("UPDATE runs SET terminal=1 WHERE run_id=?", run)
		return err
	}
	return nil
}

func (j *Journal) Replay(run string, after int64) ([]Envelope, error) {
	var batch []Envelope
	err := j.transaction(func(tx *sql.Tx) error {
		var max int64
		var thread string
		if err := tx.QueryRow("SELECT thread_id,COALESCE((SELECT MAX(sequence) FROM events WHERE run_id=?),0) FROM runs WHERE run_id=?", run, run).Scan(&thread, &max); err != nil {
			return err
		}
		if after < 0 || after > max {
			return ErrCursor
		}
		rows, err := tx.Query("SELECT sequence,payload FROM events WHERE run_id=? AND sequence>? ORDER BY sequence LIMIT 256", run, after)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			e, err := readEnvelope(rows, run, thread)
			if err != nil {
				return err
			}
			batch = append(batch, e)
		}
		return rows.Err()
	})
	if err != nil {
		return nil, err
	}
	return batch, nil
}

// Abort closes only persisted lifecycles. A repeated cancel after a terminal
// event is a no-op, including when a concurrent normal finish won the race.
func (j *Journal) Abort(run, code, message string) error {
	return j.transaction(func(tx *sql.Tx) error {
		var thread string
		var terminal bool
		err := tx.QueryRow("SELECT thread_id,terminal FROM runs WHERE run_id=?", run).Scan(&thread, &terminal)
		if err == sql.ErrNoRows || terminal {
			return nil
		}
		if err != nil {
			return err
		}
		return abort(tx, run, thread, code, message)
	})
}

func validRemote(remote string) bool {
	return remote != "" && utf8.RuneCountInString(remote) <= 256 && !strings.ContainsAny(remote, "\r\n\x00")
}

func (j *Journal) SeedSession(thread, remote string) error {
	if !validRemote(remote) {
		return errors.New("invalid remote session id")
	}
	return j.transaction(func(tx *sql.Tx) error {
		if err := checkBinding(tx, thread, remote); err != nil {
			return err
		}
		_, err := tx.Exec("INSERT OR IGNORE INTO acp_sessions VALUES(?,?)", thread, remote)
		return err
	})
}

func (j *Journal) RemoteSession(thread string) (string, error) {
	var remote string
	err := j.db.QueryRow("SELECT remote_id FROM acp_sessions WHERE thread=?", thread).Scan(&remote)
	if err == sql.ErrNoRows {
		return "", nil
	}
	return remote, err
}

func (j *Journal) BoundToOtherThread(thread, remote string) (bool, error) {
	var found bool
	err := j.db.QueryRow("SELECT EXISTS(SELECT 1 FROM acp_sessions WHERE remote_id=? AND thread<>?)", remote, thread).Scan(&found)
	return found, err
}

func (j *Journal) ForgetSession(thread string) error {
	_, err := j.db.Exec("DELETE FROM acp_sessions WHERE thread=?", thread)
	return err
}

// MarkDispatched persists a newly assigned session and dispatch marker
// together before the engine receives the prompt. Empty remote keeps the mapping.
func (j *Journal) MarkDispatched(run, remote string) error {
	if remote != "" && !validRemote(remote) {
		return errors.New("invalid remote session id")
	}
	return j.transaction(func(tx *sql.Tx) error {
		var thread string
		if err := tx.QueryRow("SELECT thread_id FROM runs WHERE run_id=? AND terminal=0", run).Scan(&thread); err != nil {
			return err
		}
		if remote != "" {
			if err := checkBinding(tx, thread, remote); err != nil {
				return err
			}
			if _, err := tx.Exec("INSERT OR REPLACE INTO acp_sessions VALUES(?,?)", thread, remote); err != nil {
				return err
			}
		}
		_, err := tx.Exec("UPDATE runs SET dispatched=1 WHERE run_id=?", run)
		return err
	})
}

func (j *Journal) HasThread(thread, excluding string) (bool, error) {
	var found bool
	err := j.db.QueryRow("SELECT EXISTS(SELECT 1 FROM runs WHERE thread_id=? AND dispatched=1 AND run_id<>?)", thread, excluding).Scan(&found)
	return found, err
}

// RunState verifies thread ownership before a subscriber reads any payload.
func (j *Journal) RunState(run, thread string) (exists, terminal bool, err error) {
	err = j.db.QueryRow("SELECT terminal FROM runs WHERE run_id=? AND thread_id=?", run, thread).Scan(&terminal)
	if err == sql.ErrNoRows {
		return false, false, nil
	}
	return err == nil, terminal, err
}

// Check ownership in the same transaction as the write. Two sessions can
// finish ACP initialization concurrently and return the same remote ID.
func checkBinding(tx *sql.Tx, thread, remote string) error {
	var conflict bool
	if err := tx.QueryRow("SELECT EXISTS(SELECT 1 FROM acp_sessions WHERE remote_id=? AND thread<>?)", remote, thread).Scan(&conflict); err != nil {
		return err
	}
	if conflict {
		return errors.New("remote session already bound")
	}
	return nil
}
