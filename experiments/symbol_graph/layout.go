//go:build ignore

// Compare final function addresses and bytes offline, outside the build timer.
// Usage: go run layout.go /path/to/RESULTS/snapshots > layout.csv
package main

import (
	"bytes"
	"crypto/sha256"
	"debug/elf"
	"encoding/csv"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

type function struct {
	addr uint64
	code []byte
}

func functions(path string) (map[string]function, error) {
	f, err := elf.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	text := f.Section(".text")
	if text == nil {
		return nil, fmt.Errorf("no .text in %s", path)
	}
	b, err := text.Data()
	if err != nil {
		return nil, err
	}
	symbols, err := f.Symbols()
	if err != nil {
		return nil, err
	}
	// Omit ambiguous names and aliases. The byte counts below measure
	// function payload, excluding padding and other executable sections.
	counts := make(map[string]int)
	addresses := make(map[uint64]int)
	var candidates []elf.Symbol
	for _, s := range symbols {
		if elf.ST_TYPE(s.Info) != elf.STT_FUNC || s.Size == 0 || s.Name == "" || int(s.Section) >= len(f.Sections) || f.Sections[s.Section] != text {
			continue
		}
		candidates = append(candidates, s)
		counts[s.Name]++
		addresses[s.Value]++
	}
	result := make(map[string]function)
	for _, s := range candidates {
		if counts[s.Name] != 1 || addresses[s.Value] != 1 {
			continue
		}
		start := s.Value - text.Addr
		if start >= uint64(len(b)) || s.Size > uint64(len(b))-start {
			return nil, fmt.Errorf("invalid function %q in %s", s.Name, path)
		}
		result[s.Name] = function{s.Value, b[start : start+s.Size]}
	}
	if len(result) == 0 {
		return nil, fmt.Errorf("no unique .text functions in %s", path)
	}
	return result, nil
}

// Verify an offline reconstruction from the preceding executable and new
// 4 KiB blocks. Counts exclude the manifest. This is potential output reuse,
// independent of whether the linker could predict the matching blocks.
func blocks(previous, current string) (int, int, int, error) {
	old, err := os.ReadFile(previous)
	if err != nil {
		return 0, 0, 0, err
	}
	next, err := os.ReadFile(current)
	if err != nil {
		return 0, 0, 0, err
	}
	const n = 4096
	cache := make(map[[32]byte][]byte)
	for i := 0; i < len(old); i += n {
		b := old[i:min(i+n, len(old))]
		cache[sha256.Sum256(b)] = b
	}
	result := sha256.New()
	var reused, inPlace int
	for i := 0; i < len(next); i += n {
		b := next[i:min(i+n, len(next))]
		if hit, ok := cache[sha256.Sum256(b)]; ok {
			b = hit
			reused += len(b)
			if i+len(b) <= len(old) && bytes.Equal(old[i:i+len(b)], b) {
				inPlace += len(b)
			}
		}
		result.Write(b)
	}
	if sha256.Sum256(next) != [32]byte(result.Sum(nil)) {
		return 0, 0, 0, fmt.Errorf("block reconstruction failed for %s", current)
	}
	return len(next), reused, inPlace, nil
}

func run() error {
	w := csv.NewWriter(os.Stdout)
	if err := w.Write([]string{"step", "target", "functions", "matched_names", "same_address", "same_address_size", "same_address_size_bytes", "payload_bytes", "identical_payload_bytes_at_address", "elf_bytes", "reused_4k_bytes", "same_offset_4k_bytes"}); err != nil {
		return err
	}
	prev := make(map[string]map[string]function)
	prevFile := make(map[string]string)
	// datadog.py saves only changed binaries. Read the initial state first.
	steps := []string{"start", "single1", "single2", "single3", "single4", "all1", "all2", "all3", "all4"}
	fixed := len(os.Args) == 3 && os.Args[2] == "-fixed"
	if fixed {
		steps = []string{"start", "single1", "all1", "body"}
	}
	for _, step := range steps {
		dir := filepath.Join(os.Args[1], step)
		entries, err := os.ReadDir(dir)
		if err != nil {
			return err
		}
		want := 6
		if strings.HasPrefix(step, "single") || step == "body" {
			want = 1
		}
		if len(entries) != want {
			return fmt.Errorf("%s: expected %d binaries, got %d", step, want, len(entries))
		}
		for _, e := range entries {
			name := e.Name()
			path := filepath.Join(dir, name)
			previous := prevFile[name]
			if step == "start" || !fixed {
				prevFile[name] = path
			}
			symbols, err := functions(path)
			if err != nil {
				return err
			}
			old := prev[name]
			if step == "start" || !fixed {
				prev[name] = symbols
			}
			if step == "start" {
				continue
			}
			if old == nil {
				return fmt.Errorf("no baseline for %s", name)
			}
			var matched, addr, layout, same, totalBytes, equalBytes int
			for k, v := range symbols {
				totalBytes += len(v.code)
				p, ok := old[k]
				if !ok {
					continue
				}
				matched++
				if p.addr != v.addr {
					continue
				}
				addr++
				if len(p.code) != len(v.code) {
					continue
				}
				layout++
				if !bytes.Equal(p.code, v.code) {
					continue
				}
				same++
				equalBytes += len(v.code)
			}
			size, reused, inPlace, err := blocks(previous, path)
			if err != nil {
				return err
			}
			fields := []string{step, name}
			for _, x := range []int{len(symbols), matched, addr, layout, same, totalBytes, equalBytes, size, reused, inPlace} {
				fields = append(fields, strconv.Itoa(x))
			}
			if err := w.Write(fields); err != nil {
				return err
			}
		}
	}
	w.Flush()
	return w.Error()
}

func main() {
	if len(os.Args) != 2 && !(len(os.Args) == 3 && os.Args[2] == "-fixed") {
		fmt.Fprintln(os.Stderr, "expected snapshots directory and optional -fixed")
		os.Exit(2)
	}
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
