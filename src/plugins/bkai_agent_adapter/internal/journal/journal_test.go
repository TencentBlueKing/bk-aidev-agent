package journal

import (
	"database/sql"
	"errors"
	"os"
	"path/filepath"
	"sync"
	"testing"

	"aidev/adapter/internal/protocol"
)

func root(t *testing.T) string {
	t.Helper()
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	return filepath.Join(dir, "journal")
}
func openTest(t *testing.T, dir string) *Journal {
	t.Helper()
	j, err := Open(dir, "identity")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { j.Close() })
	return j
}
func check(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}
func TestLockAndIdentity(t *testing.T) {
	dir := root(t)
	j := openTest(t, dir)
	if other, err := Open(dir, "identity"); err == nil {
		other.Close()
		t.Fatal("duplicate lock")
	}
	check(t, j.Close())
	if _, err := Open(dir, "wrong"); !errors.Is(err, ErrIdentity) {
		t.Fatal(err)
	}
	openTest(t, dir)
	for name, mode := range map[string]os.FileMode{"": 0700, "events.sqlite3": 0600, ".journal.lock": 0600} {
		s, err := os.Stat(filepath.Join(dir, name))
		check(t, err)
		if s.Mode().Perm() != mode {
			t.Fatal(name, s.Mode())
		}
	}
}
func TestRefuseLinks(t *testing.T) {
	for _, name := range []string{"", ".journal.lock", "events.sqlite3", "events.sqlite3-wal"} {
		dir := root(t)
		target := dir + "-other"
		check(t, os.WriteFile(target, []byte("unchanged"), 0600))
		if name != "" {
			check(t, os.Mkdir(dir, 0700))
		}
		check(t, os.Symlink(target, filepath.Join(dir, name)))
		if j, err := Open(dir, "id"); err == nil {
			j.Close()
			t.Fatal(name)
		}
		b, err := os.ReadFile(target)
		check(t, err)
		if string(b) != "unchanged" {
			t.Fatal("changed target")
		}
	}
}
func TestConcurrentClaim(t *testing.T) {
	j := openTest(t, root(t))
	var wg sync.WaitGroup
	created := make(chan bool, 12)
	for i := 0; i < 12; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			ok, err := j.Claim("r", "t", "fp")
			if err != nil {
				t.Error(err)
			}
			created <- ok
		}()
	}
	wg.Wait()
	close(created)
	n := 0
	for ok := range created {
		if ok {
			n++
		}
	}
	if n != 1 {
		t.Fatal(n)
	}
	if _, err := j.Claim("r", "t", "other"); err == nil {
		t.Fatal("fingerprint conflict")
	}
	if _, err := j.Claim("bad\n", "t", "fp"); err == nil {
		t.Fatal("invalid id")
	}
}
func TestRollbackCursorAndTerminal(t *testing.T) {
	j := openTest(t, root(t))
	_, err := j.Claim("r", "t", "fp")
	check(t, err)
	if err = j.Append("r", []protocol.Event{{"type": "CUSTOM"}, {"bad": make(chan int)}}, true); err == nil {
		t.Fatal("invalid event")
	}
	batch, err := j.Replay("r", 0)
	check(t, err)
	if len(batch) != 1 {
		t.Fatal(batch)
	}
	for _, cursor := range []int64{-1, 2} {
		if _, err = j.Replay("r", cursor); err != ErrCursor {
			t.Fatal(err)
		}
	}
	if _, err = j.Replay("unknown", 0); err != sql.ErrNoRows {
		t.Fatal(err)
	}
	check(t, j.Append("r", []protocol.Event{{"type": "RUN_FINISHED"}}, true))
	check(t, j.Append("r", []protocol.Event{{"type": "CUSTOM"}}, false))
	batch, err = j.Replay("r", 1)
	check(t, err)
	if len(batch) != 1 || batch[0].ID != "r:2" {
		t.Fatal(batch)
	}
}
func TestRestart(t *testing.T) {
	dir := root(t)
	j := openTest(t, dir)
	_, err := j.Claim("r", "t", "fp")
	check(t, err)
	_, err = j.Claim("pending", "unassigned", "fp")
	check(t, err)
	check(t, j.SeedSession("unassigned", "b"))
	check(t, j.MarkDispatched("r", "a"))
	m := protocol.NewMapper("r", "t")
	events, err := m.Update(map[string]any{"sessionUpdate": "tool_call", "toolCallId": "x"})
	check(t, err)
	check(t, j.Append("r", events, false))
	check(t, j.Close())
	for i := 0; i < 2; i++ {
		j = openTest(t, dir)
		batch, err := j.Replay("r", 3)
		check(t, err)
		if len(batch) != 4 || batch[3].Event["code"] != "EXECUTION_UNKNOWN" {
			t.Fatal(batch)
		}
		var remaining string
		check(t, j.db.QueryRow("SELECT group_concat(thread) FROM acp_sessions").Scan(&remaining))
		if remaining != "unassigned" {
			t.Fatal(remaining)
		}
		check(t, j.Close())
	}
}
func TestLegacyMigration(t *testing.T) {
	dir := root(t)
	check(t, os.Mkdir(dir, 0700))
	db, err := sql.Open("sqlite3", filepath.Join(dir, "events.sqlite3"))
	check(t, err)
	_, err = db.Exec(`CREATE TABLE runs(run_id TEXT PRIMARY KEY,thread_id TEXT,fingerprint TEXT,terminal INTEGER DEFAULT 0);
 INSERT INTO runs VALUES('old','thread','f',0);
 CREATE TABLE acp_sessions(thread TEXT PRIMARY KEY,remote_id TEXT);
 INSERT INTO acp_sessions VALUES('thread','session');`)
	check(t, err)
	check(t, db.Close())
	j := openTest(t, dir)
	var count int
	check(t, j.db.QueryRow("SELECT count(*) FROM acp_sessions").Scan(&count))
	if count != 0 {
		t.Fatal(count)
	}
	batch, err := j.Replay("old", 0)
	check(t, err)
	if len(batch) != 2 || batch[0].Event["type"] != "RUN_STARTED" || batch[1].Event["type"] != "RUN_ERROR" {
		t.Fatal(batch)
	}
}

func TestSessionAndCancellation(t *testing.T) {
	j := openTest(t, root(t))
	if err := j.SeedSession("t", "bad\n"); err == nil {
		t.Fatal("invalid remote")
	}
	check(t, j.SeedSession("t", "old"))
	check(t, j.SeedSession("t", "ignored"))
	remote, err := j.RemoteSession("t")
	check(t, err)
	if remote != "old" {
		t.Fatal(remote)
	}
	other, err := j.BoundToOtherThread("different", "old")
	check(t, err)
	if !other {
		t.Fatal("lost binding")
	}
	_, err = j.Claim("r", "t", "fp")
	check(t, err)
	check(t, j.MarkDispatched("r", "new"))
	for id, want := range map[string]bool{"r": false, "next": true} {
		found, err := j.HasThread("t", id)
		check(t, err)
		if found != want {
			t.Fatal(id)
		}
	}
	check(t, j.Append("r", []protocol.Event{{"type": "TEXT_MESSAGE_START", "messageId": "m"}}, false))
	for i := 0; i < 2; i++ {
		check(t, j.Abort("r", "CANCELLED", "cancelled"))
	}
	if err = j.MarkDispatched("r", "late"); err == nil {
		t.Fatal("dispatched after cancel")
	}
	batch, err := j.Replay("r", 2)
	check(t, err)
	if len(batch) != 2 || batch[0].Event["type"] != "TEXT_MESSAGE_END" || batch[1].Event["code"] != "CANCELLED" {
		t.Fatal(batch)
	}
	remote, err = j.RemoteSession("t")
	check(t, err)
	if remote != "new" {
		t.Fatal(remote)
	}
	check(t, j.ForgetSession("t"))
	remote, err = j.RemoteSession("t")
	check(t, err)
	if remote != "" {
		t.Fatal(remote)
	}
}

func TestCorruptRecoveryRollsBack(t *testing.T) {
	dir := root(t)
	j := openTest(t, dir)
	_, err := j.Claim("r", "t", "fp")
	check(t, err)
	check(t, j.MarkDispatched("r", "remote"))
	_, err = j.db.Exec("UPDATE events SET payload=payload || ' trailing'")
	check(t, err)
	if _, err = j.Replay("r", 0); err == nil {
		t.Fatal("accepted corrupt envelope")
	}
	check(t, j.Close())
	if other, err := Open(dir, "identity"); err == nil {
		other.Close()
		t.Fatal("recovered corrupt journal")
	}
	db, err := sql.Open("sqlite3", filepath.Join(dir, "events.sqlite3"))
	check(t, err)
	defer db.Close()
	var remote string
	var terminal int
	check(t, db.QueryRow("SELECT remote_id,terminal FROM acp_sessions JOIN runs ON thread=thread_id").Scan(&remote, &terminal))
	if remote != "remote" || terminal != 0 {
		t.Fatal("partial recovery")
	}
}

func TestConcurrentBindingOwnership(t *testing.T) {
	j := openTest(t, root(t))
	results := make(chan error, 2)
	for _, id := range []string{"a", "b"} {
		_, err := j.Claim(id, id, "fp")
		check(t, err)
		go func(run string) { results <- j.MarkDispatched(run, "shared") }(id)
	}
	first, second := <-results, <-results
	if (first == nil) == (second == nil) {
		t.Fatal("expected exactly one owner")
	}
	a, err := j.RemoteSession("a")
	check(t, err)
	b, err := j.RemoteSession("b")
	check(t, err)
	if a+b != "shared" {
		t.Fatal("inconsistent mapping")
	}
	if err = j.SeedSession("third", "shared"); err == nil {
		t.Fatal("accepted conflicting seed")
	}
}
