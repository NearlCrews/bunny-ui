package main

import (
	"archive/tar"
	"bytes"
	"errors"
	"io"
	"net"
	"os"
	"os/exec"
	"testing"
	"time"
)

func TestOnlyAKnownMessageIsAccepted(t *testing.T) {
	good := `{"id":"a-1","revision":1,"label":"ht-ridge","state":"open"}`
	web := func(id, account string) string {
		return `{"revision":1,"label":"a","state":"open","phone":{"id":"` + id + `","revision":1,"state":"open","account":"` + account + `"}}`
	}
	for line, want := range map[string]bool{
		`{"plan":{"epoch":"db"}}`:                                                                 false,
		`{"plan":{"epoch":"db","names":null}}`:                                                    false,
		`{"plan":{"names":[]}}`:                                                                   false,
		`{"plan":{"epoch":"db","names":[]},"forget":{"id":"a-1"}}`:                                false,
		`{"plan":{"epoch":"db","names":[{"id":"a","label":"a","state":"open"}]}}`:                 false,
		`{"key":{"id":"a-1","key":"k"}}`:                                                          false,
		`{"plan":{"epoch":"db","names":[]}}`:                                                      true,
		`{"plan":{"epoch":"db","names":[` + good + `]}}`:                                          true,
		`{"key":{"id":"a-1","revision":1,"key":"k"}}`:                                             true,
		`{"forget":{"id":"a-1"}}`:                                                                 true,
		`{"plan":{"epoch":"db","names":[` + good + `,` + good + `]}}`:                             false,
		`{"plan":{"epoch":"db","names":[{"id":"../x","revision":1,"label":"a","state":"open"}]}}`: false,
		`{"plan":{"epoch":"db","names":[{"id":"a","revision":1,"label":"A.b","state":"open"}]}}`:  false,
		`{"plan":{"epoch":"db","names":[{"id":"a","revision":1,"label":"a","state":"other"}]}}`:   false,
		`{"plan":{"epoch":"db","names":[{"id":"web","revision":1,"label":"a","state":"open"}]}}`:  false,
		`{"plan":{"epoch":"db","names":[],"web":{"revision":1,"label":"a","state":"open"}}}`:      true,
		`{"plan":{"epoch":"db","names":[],"web":{"revision":1,"label":"a.b","state":"open"}}}`:    false,
		`{"plan":{"epoch":"db","names":[],"web":{"revision":1,"label":"a","state":"closed"}}}`:    false,
		`{"plan":{"epoch":"db","names":[],"web":{"label":"a","state":"open"}}}`:                   false,
		`{"plan":{"epoch":"db","names":[],"web":` + web(`a-1`, `a@b.c`) + `}}`:                    true,
		`{"plan":{"epoch":"db","names":[],"web":` + web(`a-1`, ``) + `}}`:                         false,
		`{"plan":{"epoch":"db","names":[],"web":` + web(`web`, `a@b.c`) + `}}`:                    false,
		`{"plan":{"epoch":"db","names":[` + good + `],"web":` + web(`a-1`, `a@b.c`) + `}}`:        false,
		`{"key":{"id":"a-1","revision":1}}`:                                                       false,
		`{"forget":{"id":""}}`:                                                                    false,
		`{}`:                                                                                      false,
		`not json tskey-auth-secret`:                                                              false,
	} {
		if _, err := readMessage([]byte(line)); (err == nil) != want {
			t.Errorf("%s: %v", line, err)
		}
	}
}

func TestTheHeaderNamesTheAppAndThePublication(t *testing.T) {
	address := func(text string) net.Addr {
		got, err := net.ResolveTCPAddr("tcp", text)
		if err != nil {
			t.Fatal(err)
		}
		return got
	}
	got, err := proxyHeader("p1", address("100.64.0.9:50000"), address("100.64.0.1:4403"))
	want := "\r\n\r\n\x00\r\nQUIT\n\x21\x11\x00\x11" + "\x64\x40\x00\x09\x64\x40\x00\x01\xc3\x50\x11\x33" + "\xe0\x00\x02p1"
	if err != nil || string(got) != want {
		t.Fatalf("%q %v", got, err)
	}
	six, err := proxyHeader("p1", address("[fd7a::9]:1"), address("[fd7a::1]:4403"))
	if err != nil || six[13] != familyTCP6 || len(six) != 16+36+5 {
		t.Fatalf("%q %v", six, err)
	}
	if _, err := proxyHeader("p1", address("[fd7a::9]:1"), address("100.64.0.1:4403")); err == nil {
		t.Fatal("two kinds of address")
	}
}

func TestASecondPublisherDoesNotStart(t *testing.T) {
	state := stateDir(t.TempDir())
	lock, err := state.lock()
	if err != nil {
		t.Fatal(err)
	}
	if _, err := state.lock(); !errors.Is(err, errRunning) {
		t.Fatalf("two locks: %v", err)
	}
	lock.Close()
	if state.alive() {
		t.Fatal("alive without a publisher")
	}
	if err := state.touch(); err != nil || !state.alive() {
		t.Fatalf("not alive: %v", err)
	}
	future := time.Now().Add(time.Hour)
	if err := os.Chtimes(state.path("alive"), future, future); err != nil {
		t.Fatal(err)
	}
	if state.alive() {
		t.Fatal("the heartbeat is in the future")
	}
}

func TestAForeignArchiveChangesNothing(t *testing.T) {
	for _, path := range []string{"../escape", "/etc/passwd", "loose", "a/../../b", "bad_id/name.json"} {
		var archive bytes.Buffer
		writer := tar.NewWriter(&archive)
		writer.WriteHeader(&tar.Header{Name: path, Mode: 0o600, Size: 1})
		writer.Write([]byte("x"))
		writer.Close()
		state := stateDir(t.TempDir())
		if err := state.unpack(&archive); err == nil {
			t.Errorf("%s was accepted", path)
		}
		if ids, _ := state.ids(); len(ids) > 0 {
			t.Errorf("%s left %v", path, ids)
		}
	}
	state := stateDir(t.TempDir())
	if err := state.unpack(bytes.NewReader(nil)); err == nil {
		t.Error("an empty archive was accepted")
	}
}

func TestAFailedPackLeavesTheStateUsable(t *testing.T) {
	state := stateDir(t.TempDir())
	if err := (remembered{Epoch: "db", Joined: true}).write(state.path("names", "p1")); err != nil {
		t.Fatal(err)
	}
	reader, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	reader.Close()
	defer writer.Close()
	if err := state.pack(writer); err == nil {
		t.Fatal("a broken target went unnoticed")
	}
	if moved, _ := state.moved(); moved {
		t.Fatal("the state is marked although nothing was packed")
	}
}

func TestPackWithBrokenStdoutLeavesTheStateUsable(t *testing.T) {
	const runPack = "BUNNY_UI_TEST_PACK_WITH_BROKEN_STDOUT"
	if os.Getenv(runPack) == "1" {
		os.Args = []string{"publisher", "pack"}
		main()
		return
	}
	state := stateDir(t.TempDir())
	if err := (remembered{Epoch: "db", Joined: true}).write(state.path("names", "p1")); err != nil {
		t.Fatal(err)
	}
	reader, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	reader.Close()
	defer writer.Close()
	cmd := exec.Command(os.Args[0], "-test.run=^TestPackWithBrokenStdoutLeavesTheStateUsable$")
	cmd.Env = append(os.Environ(), runPack+"=1", "BUNNY_UI_PUBLISHER_STATE_DIR="+string(state))
	cmd.Stdout = writer
	if err := cmd.Run(); err == nil || cmd.ProcessState.ExitCode() != 1 {
		t.Fatalf("expected a reported write error, got %v", err)
	}
	if moved, err := state.moved(); err != nil || moved {
		t.Fatalf("state unusable after a broken stdout: moved=%v, %v", moved, err)
	}
}

type interruptedArchive struct {
	bytes.Buffer
	remaining int
}

func (w *interruptedArchive) Write(p []byte) (int, error) {
	n, err := w.Buffer.Write(p[:min(len(p), w.remaining)])
	w.remaining -= n
	if w.remaining == 0 {
		return n, io.ErrClosedPipe
	}
	return n, err
}

func TestAFailedPackCloseFencesOnlyACompleteArchive(t *testing.T) {
	newState := func() stateDir {
		state := stateDir(t.TempDir())
		t.Helper()
		if err := (remembered{Epoch: "db", Joined: true}).write(state.path("names", "p1")); err != nil {
			t.Fatal(err)
		}
		return state
	}
	var valid bytes.Buffer
	if err := newState().pack(&valid); err != nil {
		t.Fatal(err)
	}
	for _, cut := range []int{tarBlockSize + 1, 1, 0} {
		source, destination := newState(), stateDir(t.TempDir())
		archive := &interruptedArchive{remaining: valid.Len() - cut}
		if err := source.pack(archive); !errors.Is(err, io.ErrClosedPipe) {
			t.Fatalf("cut %d bytes: missing write failure: %v", cut, err)
		}
		complete := cut == 0
		if moved, err := source.moved(); err != nil || moved != complete {
			t.Fatalf("cut %d bytes: moved = %v, error = %v", cut, moved, err)
		}
		if err := destination.unpack(archive); (err == nil) != complete {
			t.Fatalf("cut %d bytes: unexpected unpack result: %v", cut, err)
		}
		if !complete {
			if err := source.pack(&bytes.Buffer{}); err != nil {
				t.Fatalf("cut %d bytes: retry failed: %v", cut, err)
			}
		}
	}
}

func TestAnEmptyPublisherCannotBeMoved(t *testing.T) {
	state := stateDir(t.TempDir())
	if err := state.pack(&bytes.Buffer{}); err == nil {
		t.Fatal("an empty publisher was packed")
	}
	if moved, err := state.moved(); err != nil || moved {
		t.Fatalf("the source was fenced: %v", err)
	}
}

func TestAStateArchiveNeedsItsTerminator(t *testing.T) {
	var legacy bytes.Buffer
	archive := tar.NewWriter(&legacy)
	if err := tarFile(archive, "p1/name.json", []byte("{}")); err != nil {
		t.Fatal(err)
	}
	if err := archive.Close(); err != nil {
		t.Fatal(err)
	}
	for _, cut := range []int{tarBlockSize, 2 * tarBlockSize} {
		state := stateDir(t.TempDir())
		partial := legacy.Bytes()[:legacy.Len()-cut]
		if err := state.unpack(bytes.NewReader(partial)); err == nil {
			t.Fatal("a partial archive activated the destination")
		}
		if err := state.unpack(bytes.NewReader(legacy.Bytes())); err != nil {
			t.Fatalf("the complete legacy archive could not be restored: %v", err)
		}
	}
}

func TestAStateArchiveMustMatchItsManifest(t *testing.T) {
	var packed bytes.Buffer
	archive := tar.NewWriter(&packed)
	if err := tarFile(archive, "p1/name.json", []byte("{}")); err != nil {
		t.Fatal(err)
	}
	if err := tarFile(archive, archiveManifest, []byte(`["p1/name.json","p2/name.json"]`)); err != nil {
		t.Fatal(err)
	}
	if err := archive.Close(); err != nil {
		t.Fatal(err)
	}
	if err := stateDir(t.TempDir()).unpack(&packed); err == nil {
		t.Fatal("the manifest named a file that never arrived")
	}
}

func TestAPackedStateDoesNotStart(t *testing.T) {
	state := stateDir(t.TempDir())
	if err := (remembered{Epoch: "db", Joined: true}).write(state.path("names", "p1")); err != nil {
		t.Fatal(err)
	}
	if err := state.pack(&bytes.Buffer{}); err != nil {
		t.Fatal(err)
	}
	t.Setenv("BUNNY_UI_PUBLISHER_DIR", t.TempDir())
	if err := serve(state); !errors.Is(err, errMoved) {
		t.Fatalf("it started: %v", err)
	}
}
