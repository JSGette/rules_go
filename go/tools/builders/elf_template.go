// Copyright 2026 The Bazel Authors. All rights reserved.
// Licensed under the Apache License, Version 2.0 (the "License").

package main

import (
	"bytes"
	"crypto/sha1"
	"debug/elf"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
)

// Section-relative contributions of go.o to the final executable.
// Paths and the full host linker map must never enter the action outputs.
type hostExtent struct{ Start, Size uint64 }

const localRelocShards = 2

type hostLayout struct {
	Text, Info hostExtent
	PC         *hostExtent `json:",omitempty"`
	Projected  bool        `json:",omitempty"`
	Sharded    bool        `json:",omitempty"`
	Relocated  bool        `json:",omitempty"`
}

func (e hostExtent) slice(data []byte) ([]byte, error) {
	if e.Size == 0 || e.Start > uint64(len(data)) || e.Size > uint64(len(data))-e.Start {
		return nil, fmt.Errorf("invalid Go contribution %+v", e)
	}
	return data[e.Start : e.Start+e.Size], nil
}

func hostPlacements(raw []byte, object string, f, goFile *elf.File) (hostLayout, error) {
	return hostSections(raw, object, f, goFile, nil)
}
func hostSections(raw []byte, object string, f, goFile *elf.File, extra map[string]hostExtent) (hostLayout, error) {
	var layout hostLayout
	var pending string
	for _, line := range strings.Split(string(raw), "\n") {
		fields := strings.Fields(line)
		if len(fields) == 3 && pending != "" {
			fields = append([]string{pending}, fields...)
		}
		pending = ""
		if len(fields) == 1 && strings.HasPrefix(fields[0], ".debug_") {
			pending = fields[0]
		}
		if len(fields) != 4 || fields[3] != object {
			continue
		}
		name := fields[0]
		var dest *hostExtent
		var other hostExtent
		switch name {
		case ".text":
			dest = &layout.Text
		case ".debug_info":
			dest = &layout.Info
		default:
			if extra != nil {
				if old, ok := extra[name]; ok {
					other = old
					dest = &other
				}
			}
			if dest == nil {
				continue
			}
		}
		addr, aerr := strconv.ParseUint(fields[1], 0, 64)
		size, serr := strconv.ParseUint(fields[2], 0, 64)
		s, in := f.Section(name), goFile.Section(name)
		if aerr != nil || serr != nil || dest.Size != 0 || s == nil || in == nil || size == 0 || size != in.Size || addr < s.Addr || size > s.Size || addr-s.Addr > s.Size-size {
			return layout, fmt.Errorf("invalid %s in host linker map", name)
		}
		*dest = hostExtent{addr - s.Addr, size}
		if extra != nil {
			extra[name] = *dest
		}
	}
	if layout.Text.Size == 0 || layout.Info.Size == 0 {
		return layout, fmt.Errorf("missing go.o text or debug info in GNU linker map")
	}
	return layout, nil
}

// Reproduce the GNU BFD 2.40 --build-id=sha1 format, including its
// treatment of the three trailing symbol/string tables and the yet-unwritten
// build ID note. Check on a real link before allowing any materialization.
func hostID(data []byte, verify bool) error {
	f, table, err := dwarfELF(data)
	if err != nil {
		return err
	}
	le := binary.LittleEndian
	h := sha1.New()
	eh := bytes.Clone(data[:64])
	clear(eh[32:48])
	h.Write(eh)
	ph, err := (hostExtent{le.Uint64(data[32:]), uint64(le.Uint16(data[54:])) * uint64(le.Uint16(data[56:]))}).slice(data)
	if err != nil {
		return err
	}
	h.Write(ph)
	var id []byte
	for i, s := range f.Sections {
		sh := bytes.Clone(data[table+64*i : table+64*(i+1)])
		clear(sh[24:32])
		h.Write(sh)
		if s.Type == elf.SHT_NOBITS || s.FileSize == 0 || s.Name == ".symtab" || s.Name == ".strtab" || s.Name == ".shstrtab" {
			continue
		}
		b, err := (hostExtent{s.Offset, s.FileSize}).slice(data)
		if err != nil {
			return err
		}
		if s.Name == elfGNUBuildIDSection {
			if id != nil || len(b) != 16+sha1.Size || s.Type != elf.SHT_NOTE || string(b[12:16]) != "GNU\x00" {
				return fmt.Errorf("unsupported GNU build ID")
			}
			id = b[16:]
			h.Write(make([]byte, len(b)))
		} else {
			h.Write(b)
		}
	}
	sum := h.Sum(nil)
	if id == nil || (verify && !bytes.Equal(id, sum)) {
		return fmt.Errorf("ELF template requires a reproducible GNU BFD SHA-1 build ID")
	}
	if !verify {
		copy(id, sum)
	}
	return nil
}

func recordHostLayout(path, object, mapPath, output string, deferred bool, bases []string) error {
	data, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	if err = hostID(data, true); err != nil {
		return err
	}
	f, _, err := dwarfELF(data)
	if err != nil {
		return err
	}
	obj, err := elf.Open(object)
	if err != nil {
		return err
	}
	defer obj.Close()
	raw, err := os.ReadFile(mapPath)
	if err != nil {
		return err
	}
	var extents map[string]hostExtent
	if len(bases) > 0 {
		extents = map[string]hostExtent{".gopclntab": {}}
		for _, name := range debugTargets {
			extents[name] = hostExtent{}
		}
	}
	layout, err := hostSections(raw, object, f, obj, extents)
	if err != nil {
		return err
	}
	if sec := f.Section(".debug_info"); sec.Flags != elf.SHF_COMPRESSED || sec.Addralign != 1 {
		return fmt.Errorf("expected compressed .debug_info with unit alignment")
	}
	if len(bases) > 0 {
		pc := extents[".gopclntab"]
		if pc.Size == 0 {
			return fmt.Errorf("missing gopclntab placement")
		}
		layout.PC = &pc
		layout.Sharded = len(bases) > 1
		layout.Projected = len(bases) == len(projectedTargets)
		if err = saveDebugBases(bases, extents); err != nil {
			return err
		}
	}
	layout.Relocated = deferred
	b, err := json.Marshal(layout)
	if err != nil {
		return err
	}
	return os.WriteFile(output, b, 0666)
}

// Recompress only the changed section with the C toolchain's own BFD
// implementation. The Go zlib encoder would produce different ELF bytes.
func elfDebug(args []string) error {
	if len(args) < 5 {
		return fmt.Errorf("elfdebug requires ELF, layout, constants, objcopy, output")
	}
	var layout hostLayout
	if err := readCgoJSON(args[1], &layout); err != nil {
		return err
	}
	f, err := elf.Open(args[0])
	if err != nil {
		return err
	}
	defer f.Close()
	sec := f.Section(".debug_info")
	if sec == nil {
		return fmt.Errorf("missing debug section")
	}
	raw, err := sec.Data()
	if err != nil {
		return err
	}
	info, err := layout.Info.slice(raw)
	if err != nil {
		return err
	}
	patch, err := os.ReadFile(args[2])
	if err != nil {
		return err
	}
	if layout.PC == nil {
		if len(args) != 5 || layout.Sharded || layout.Projected {
			return fmt.Errorf("unexpected DWARF patches")
		}
	} else if layout.Projected {
		if err := fillProjected(info, args[5:]); err != nil {
			return err
		}
	} else if err := fillDebugRefs(info, args[5:], layout.Sharded); err != nil {
		return err
	}
	if err = applyConstants(info, patch); err != nil {
		return err
	}
	dir, err := os.MkdirTemp(filepath.Dir(args[4]), ".elfdebug-*")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	input, obj, compressed := filepath.Join(dir, "info"), filepath.Join(dir, "info.o"), filepath.Join(dir, "compressed.o")
	if err = os.WriteFile(input, raw, 0600); err != nil {
		return err
	}
	for _, opts := range [][]string{
		{"-I", "binary", "-O", "elf64-x86-64", "-B", "i386:x86-64", "--rename-section", ".data=.debug_info,readonly,debug,contents", input, obj},
		{"--compress-debug-sections=zlib", obj, compressed},
	} {
		if log, err := exec.Command(args[3], opts...).CombinedOutput(); err != nil {
			return fmt.Errorf("compressing debug info: %w: %s", err, log)
		}
	}
	b, err := os.ReadFile(compressed)
	if err != nil {
		return err
	}
	result, err := elf.NewFile(bytes.NewReader(b))
	if err != nil {
		return err
	}
	d := result.Section(".debug_info")
	if d == nil || d.Flags != elf.SHF_COMPRESSED || d.Size != sec.Size {
		return fmt.Errorf("unexpected objcopy output")
	}
	part, err := (hostExtent{d.Offset, d.FileSize}).slice(b)
	if err != nil {
		return err
	}
	return os.WriteFile(args[4], part, 0666)
}

// .debug_info can change compressed length. Preserve file order, raw
// alignment (not the uncompressed alignment) and section indices. Move
// only non-allocated sections entirely beyond all program segments.
func repackInfo(data, part []byte) ([]byte, error) {
	f, table, err := dwarfELF(data)
	if err != nil {
		return nil, err
	}
	le := binary.LittleEndian
	sec := f.Section(".debug_info")
	if sec == nil || sec.Offset >= uint64(table) || sec.Flags != elf.SHF_COMPRESSED || len(part) <= 24 || le.Uint64(part) != 1 || le.Uint64(part[8:]) != sec.Size || le.Uint64(part[16:]) != 1 {
		return nil, fmt.Errorf("incompatible debug section")
	}
	for _, p := range f.Progs {
		if p.Off > sec.Offset || p.Filesz > sec.Offset-p.Off {
			return nil, fmt.Errorf("debug section overlaps program segments")
		}
	}
	var order []int
	for i, s := range f.Sections {
		if s.Type == elf.SHT_NOBITS || s.FileSize == 0 {
			continue
		}
		if s.Offset > uint64(table) || s.FileSize > uint64(table)-s.Offset {
			return nil, fmt.Errorf("section outside ELF payload")
		}
		if s.Offset+s.FileSize > sec.Offset {
			order = append(order, i)
		}
	}
	sort.Slice(order, func(i, j int) bool { return f.Sections[order[i]].Offset < f.Sections[order[j]].Offset })
	headers := bytes.Clone(data[table:])
	last := int(sec.Offset)
	out := make([]byte, last, len(data)+len(part))
	copy(out, data[:last])
	for _, i := range order {
		s := f.Sections[i]
		hdr := headers[64*i:]
		align := le.Uint64(hdr[48:])
		if s.Flags&elf.SHF_ALLOC != 0 || align > 4096 || align&(align-1) != 0 || int(s.Offset) < last || !zeroPadding(data[last:s.Offset]) {
			return nil, fmt.Errorf("unsupported ELF suffix at %s", s.Name)
		}
		last = int(s.Offset + s.FileSize)
		bytes := data[s.Offset:last]
		if s == sec {
			bytes = part
		}
		out = dwarfAlign(out, align)
		le.PutUint64(hdr[24:], uint64(len(out)))
		le.PutUint64(hdr[32:], uint64(len(bytes)))
		out = append(out, bytes...)
	}
	if !zeroPadding(data[last:table]) {
		return nil, fmt.Errorf("unexpected bytes before section table")
	}
	out = dwarfAlign(out, 8)
	le.PutUint64(out[40:], uint64(len(out)))
	return append(out, headers...), nil
}

func elfFinalize(args []string) error {
	if len(args) != 5 && len(args) != 5+localRelocShards && len(args) != 7+localRelocShards {
		return fmt.Errorf("elffinalize requires ELF, layout, instructions, debug section, output")
	}
	var layout hostLayout
	if err := readCgoJSON(args[1], &layout); err != nil {
		return err
	}
	data, err := os.ReadFile(args[0])
	if err != nil {
		return err
	}
	f, _, err := dwarfELF(data)
	if err != nil {
		return err
	}
	sec := f.Section(".text")
	if sec == nil || sec.Flags&elf.SHF_COMPRESSED != 0 {
		return fmt.Errorf("missing host text")
	}
	text, err := (hostExtent{sec.Offset, sec.FileSize}).slice(data)
	if err != nil {
		return err
	}
	text, err = layout.Text.slice(text)
	if err != nil {
		return err
	}
	patch, err := os.ReadFile(args[2])
	if err != nil {
		return err
	}
	if (layout.PC != nil) != (len(args) == 7+localRelocShards) {
		return fmt.Errorf("inconsistent PC patch inputs")
	}
	if layout.PC != nil {
		if err = fillPC(data, f, *layout.PC, args[5+localRelocShards:]); err != nil {
			return err
		}
		args = args[:5+localRelocShards]
	}
	if layout.Relocated != (len(args) > 5) {
		return fmt.Errorf("incorrect number of deferred ELF relocation patches")
	}
	if layout.Relocated {
		touched := make([]byte, (len(text)+7)/8)
		for i, path := range args[5:] {
			p, err := os.ReadFile(path)
			if err != nil {
				return err
			}
			if err = applyRel32(text, p, i, touched); err != nil {
				return err
			}
		}
		if err = fillInstructions(text, patch, touched); err != nil {
			return err
		}
	} else if err = applyInstructions(text, patch); err != nil {
		return err
	}
	part, err := os.ReadFile(args[3])
	if err != nil {
		return err
	}
	data, err = repackInfo(data, part)
	if err != nil {
		return err
	}
	if err = hostID(data, false); err != nil {
		return err
	}
	if err = os.WriteFile(args[4], data, 0755); err != nil {
		return err
	}
	if err = finalizePrelinkELF(args[4]); err != nil {
		return err
	}
	return setContentBuildID(args[4])
}
