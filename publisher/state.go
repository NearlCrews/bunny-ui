package main

import (
	"archive/tar"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"
)

// The private directory of this program. Each name has its own directory, with the private key
// of its Tailscale device. Two running copies would both claim the same devices.
//
//	lock              held while a publisher runs
//	alive             its time is the last moment when the publisher was known to work
//	moved             the names went to another computer, so this copy must not start
//	names/ID/         one name
//	  name.json       what this program remembers about it
//	  tailscale/      what the Tailscale library stores
//	names/web/        the name of the web page, with web.json in place of name.json
type stateDir string

var (
	errRunning = errors.New("a publisher is already running with this state")
	errMoved   = errors.New("this state was packed for a move, so this copy must not start. " +
		"If the other copy will never run, delete the file named moved")
)

const aliveWithin = 30 * time.Second
const archiveManifest = ".bunnyui-pack-complete"
const tarBlockSize = 512
const archiveManifestLimit = 1 << 20

func (d stateDir) path(parts ...string) string {
	return filepath.Join(append([]string{string(d)}, parts...)...)
}

func (d stateDir) lock() (io.Closer, error) {
	if err := os.MkdirAll(d.path("names"), 0o700); err != nil {
		return nil, err
	}
	file, err := os.OpenFile(d.path("lock"), os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, err
	}
	// A publisher that just ended can leave the lock to a child process for a moment.
	for end := time.Now().Add(2 * time.Second); ; time.Sleep(50 * time.Millisecond) {
		err = syscall.Flock(int(file.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
		if !errors.Is(err, syscall.EWOULDBLOCK) || time.Now().After(end) {
			break
		}
	}
	if err != nil {
		file.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, errRunning
		}
		return nil, err
	}
	return file, nil
}

func (d stateDir) moved() (bool, error) {
	_, err := os.Stat(d.path("moved"))
	if errors.Is(err, fs.ErrNotExist) {
		return false, nil
	}
	return err == nil, err
}

func (d stateDir) touch() error { return os.WriteFile(d.path("alive"), nil, 0o600) }

func (d stateDir) alive() bool {
	info, err := os.Stat(d.path("alive"))
	if err != nil {
		return false
	}
	age := time.Since(info.ModTime())
	return age >= 0 && age < aliveWithin
}

func (d stateDir) ids() ([]string, error) {
	entries, err := os.ReadDir(d.path("names"))
	if err != nil {
		return nil, err
	}
	var ids []string
	for _, entry := range entries {
		if entry.IsDir() && validID.MatchString(entry.Name()) {
			ids = append(ids, entry.Name())
		}
	}
	return ids, nil
}

// remembered is what must survive a restart, apart from the device itself.
type remembered struct {
	// Epoch names the database that asked for this name last.
	Epoch string `json:"epoch"`
	// Joining is set before a key is used, so that a crash cannot lose a device that joined.
	Joining bool `json:"joining,omitempty"`
	Joined  bool `json:"joined,omitempty"`
	// A handled one-time key must not be offered again after both processes restart.
	KeyRevision int64  `json:"key_revision,omitempty"`
	KeyFailure  string `json:"key_failure,omitempty"`
	// What Tailscale assigned. It stays true while the name is off.
	FullName string `json:"full_name,omitempty"`
	DeviceID string `json:"device_id,omitempty"`
	// Lost is expired or removed. Only a new key or a later revision tries this name again.
	Lost   string `json:"lost,omitempty"`
	LostAt int64  `json:"lost_at,omitempty"`
	// Retiring lets this program delete a name whose last message was lost.
	Retiring bool `json:"retiring,omitempty"`
}

func readRemembered(dir string) (remembered, error) {
	return readMemory[remembered](filepath.Join(dir, "name.json"))
}

func (r remembered) write(dir string) error {
	return writeMemory(filepath.Join(dir, "name.json"), r)
}

func readMemory[T any](path string) (T, error) {
	var got T
	raw, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return got, nil
	}
	if err != nil {
		return got, err
	}
	return got, json.Unmarshal(raw, &got)
}

func writeMemory(path string, memory any) error {
	raw, err := json.Marshal(memory)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return err
	}
	return writeWhole(path, raw)
}

// writeWhole leaves either the old or the new content after a power failure.
func writeWhole(path string, content []byte) error {
	file, err := os.CreateTemp(filepath.Dir(path), ".new-*")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	_, err = file.Write(content)
	if err = errors.Join(err, file.Sync(), file.Close()); err != nil {
		return err
	}
	if err := os.Rename(file.Name(), path); err != nil {
		return err
	}
	return syncDirectory(filepath.Dir(path))
}

func syncDirectory(path string) error {
	directory, err := os.Open(path)
	if err != nil {
		return err
	}
	return errors.Join(directory.Sync(), directory.Close())
}

func removeSynced(path string) error {
	if err := os.Remove(path); err != nil {
		return err
	}
	return syncDirectory(filepath.Dir(path))
}

func tarFile(archive *tar.Writer, path string, content []byte) error {
	head := &tar.Header{Name: path, Mode: 0o600, Size: int64(len(content))}
	if err := archive.WriteHeader(head); err != nil {
		return err
	}
	_, err := archive.Write(content)
	return err
}

// pack writes every name to one archive, and marks this copy first, so that no moment exists
// in which both copies could start.
func (d stateDir) pack(target io.Writer) (err error) {
	lock, err := d.lock()
	if err != nil {
		return err
	}
	defer lock.Close()
	if moved, err := d.moved(); err != nil || moved {
		return errors.Join(err, errMoved)
	}
	names := d.path("names")
	var files []string
	if err := filepath.WalkDir(names, func(path string, entry fs.DirEntry, err error) error {
		if err != nil || !entry.Type().IsRegular() {
			return err
		}
		relative, err := filepath.Rel(names, path)
		if err != nil {
			return err
		}
		files = append(files, filepath.ToSlash(relative))
		return nil
	}); err != nil {
		return err
	}
	if len(files) == 0 {
		return errors.New("the publisher has no names to move")
	}
	manifest, err := json.Marshal(files)
	if err != nil {
		return err
	}
	if len(manifest) > archiveManifestLimit {
		return errors.New("the publisher has too many state files to move")
	}
	if err := writeWhole(d.path("moved"), nil); err != nil {
		return err
	}
	complete := false
	defer func() {
		if err != nil && !complete {
			err = errors.Join(err, removeSynced(d.path("moved")))
		}
	}()
	output := &countedWriter{Writer: target}
	archive := tar.NewWriter(output)
	for _, path := range files {
		raw, err := os.ReadFile(filepath.Join(names, filepath.FromSlash(path)))
		if err != nil {
			return err
		}
		if err = tarFile(archive, path, raw); err != nil {
			return err
		}
	}
	if err := tarFile(archive, archiveManifest, manifest); err != nil {
		return err
	}
	if err := archive.Flush(); err != nil {
		return err
	}
	before := output.bytes
	err = archive.Close()
	// A writer can accept the full final block and still report an error.
	// Keep the source fenced only when both terminator blocks reached the writer.
	complete = output.bytes-before == 2*tarBlockSize
	return err
}

type countedWriter struct {
	io.Writer
	bytes int64
}

func (w *countedWriter) Write(p []byte) (int, error) {
	n, err := w.Writer.Write(p)
	w.bytes += int64(n)
	if n != len(p) && err == nil {
		err = io.ErrShortWrite
	}
	return n, err
}

type countedReader struct {
	io.Reader
	bytes int64
}

func (r *countedReader) Read(p []byte) (int, error) {
	n, err := r.Reader.Read(p)
	r.bytes += int64(n)
	return n, err
}

// unpack accepts an archive only where no name would be lost: in an empty directory, or in one
// whose names were packed for a move earlier.
func (d stateDir) unpack(source io.Reader) error {
	lock, err := d.lock()
	if err != nil {
		return err
	}
	defer lock.Close()
	moved, err := d.moved()
	if err != nil {
		return err
	}
	ids, err := d.ids()
	if err != nil {
		return err
	}
	if len(ids) > 0 && !moved {
		return errors.New("this state already has names")
	}
	fresh := d.path("names.new")
	if err := os.RemoveAll(fresh); err != nil {
		return err
	}
	defer os.RemoveAll(fresh)
	var files []string
	var padding int64
	complete := false
	input := &countedReader{Reader: source}
	archive := tar.NewReader(input)
	for {
		before := input.bytes
		head, err := archive.Next()
		if errors.Is(err, io.EOF) {
			// Older backups have no manifest. A full two-block tar terminator is still
			// required, since Next also returns EOF on a cut between members.
			if input.bytes-before != padding+2*tarBlockSize {
				return errors.New("the publisher state archive ended before its terminator")
			}
			break
		}
		if err != nil {
			return err
		}
		if complete {
			return errors.New("unexpected archive member after the publisher manifest")
		}
		padding = (tarBlockSize - head.Size%tarBlockSize) % tarBlockSize
		if head.Name == archiveManifest && head.Typeflag == tar.TypeReg && head.Size <= archiveManifestLimit {
			var expected []string
			raw, err := io.ReadAll(archive)
			if err != nil || json.Unmarshal(raw, &expected) != nil || !slices.Equal(files, expected) {
				return errors.New("the publisher state archive does not match its manifest")
			}
			complete = true
			continue
		}
		id, _, inside := strings.Cut(head.Name, "/")
		if head.Typeflag != tar.TypeReg || !filepath.IsLocal(head.Name) || !inside || !validID.MatchString(id) {
			return fmt.Errorf("the archive is not a packed publisher state")
		}
		path := filepath.Join(fresh, filepath.FromSlash(head.Name))
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			return err
		}
		file, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
		if err != nil {
			return err
		}
		_, err = io.Copy(file, archive)
		if err := errors.Join(err, file.Sync(), file.Close()); err != nil {
			return err
		}
		files = append(files, head.Name)
	}
	if len(files) == 0 {
		return errors.New("the archive has no names")
	}
	if err := filepath.WalkDir(fresh, func(path string, entry fs.DirEntry, err error) error {
		if err == nil && entry.IsDir() {
			return syncDirectory(path)
		}
		return err
	}); err != nil {
		return err
	}
	if err := os.RemoveAll(d.path("names")); err != nil {
		return err
	}
	if err := os.Rename(fresh, d.path("names")); err != nil {
		return err
	}
	if err := syncDirectory(string(d)); err != nil {
		return err
	}
	if moved {
		return removeSynced(d.path("moved"))
	}
	return nil
}
