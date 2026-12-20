// Copyright 2026 The Bazel Authors. All rights reserved.
// Licensed under the Apache License, Version 2.0 (the "License").

package main

import (
	"bytes"
	"compress/zlib"
	"debug/elf"
	"encoding/binary"
	"fmt"
	"os"
	"sort"
)

// Each action owns one complete, relocated section. Keep this order in sync
// with _DWARF_SECTIONS in link.bzl. There are no cross-build file lookups.
var dwarfNames = [...]string{".debug_info", ".debug_line", ".debug_frame", ".debug_loclists", ".debug_rnglists"}

type dwarfParts [len(dwarfNames)][]byte

// Require an ordinary ELF64 section table at EOF. All program headers and
// their contents must be entirely before the suffix that we will repack.
func dwarfELF(data []byte) (*elf.File, int, error) {
	f, err := elf.NewFile(bytes.NewReader(data))
	if err != nil {
		return nil, 0, err
	}
	if f.Class != elf.ELFCLASS64 || f.Data != elf.ELFDATA2LSB || f.Machine != elf.EM_X86_64 || f.Type != elf.ET_EXEC {
		return nil, 0, fmt.Errorf("DWARF actions require an amd64 ELF executable")
	}
	le := binary.LittleEndian
	off := le.Uint64(data[40:])
	if off > uint64(len(data)) || le.Uint16(data[58:]) != 64 || int(le.Uint16(data[60:])) != len(f.Sections) || len(f.Sections) == 0 || len(data)-int(off) != 64*len(f.Sections) {
		return nil, 0, fmt.Errorf("DWARF actions require a trailing section table")
	}
	return f, int(off), nil
}

func dwarfAlign(data []byte, align uint64) []byte {
	if align <= 1 {
		return data
	}
	return append(data, make([]byte, (-len(data))&(int(align)-1))...)
}

// Make a compact intermediate ELF, keeping indices intact. Placeholders
// have both offset and size zero. Only non-allocated file bytes move.
// All slices returned here alias the original buffer or the compact ELF.
func splitDwarf(data []byte) ([]byte, dwarfParts, error) {
	var parts dwarfParts
	f, table, err := dwarfELF(data)
	if err != nil {
		return nil, parts, err
	}
	le := binary.LittleEndian
	first := table
	var order []int
	selected := map[int]bool{}
	for i, s := range f.Sections {
		if s.Type == elf.SHT_NOBITS || s.FileSize == 0 {
			continue
		}
		if s.Offset > uint64(table) || s.FileSize > uint64(table)-s.Offset {
			return nil, parts, fmt.Errorf("invalid section extent for %s", s.Name)
		}
		order = append(order, i)
		for j, name := range dwarfNames {
			if s.Name != name {
				continue
			}
			if len(parts[j]) != 0 || s.Type != elf.SHT_PROGBITS || s.Flags != 0 || s.Addralign != 1 {
				return nil, parts, fmt.Errorf("unsupported DWARF section %s", name)
			}
			first = min(first, int(s.Offset))
			parts[j] = data[s.Offset : s.Offset+s.Size]
			selected[i] = true
		}
	}
	if first == table {
		return data, parts, nil
	}
	phoff := le.Uint64(data[32:])
	if first < 64 || phoff > uint64(first) || uint64(le.Uint16(data[54:]))*uint64(le.Uint16(data[56:])) > uint64(first)-phoff {
		return nil, parts, fmt.Errorf("DWARF overlaps ELF headers")
	}
	for _, p := range f.Progs {
		if p.Off > uint64(first) || p.Filesz > uint64(first)-p.Off {
			return nil, parts, fmt.Errorf("DWARF overlaps program segment")
		}
	}
	sort.Slice(order, func(i, j int) bool { return f.Sections[order[i]].Offset < f.Sections[order[j]].Offset })
	headers := bytes.Clone(data[table:])
	out := make([]byte, first, len(data))
	copy(out, data[:first])
	last := first
	for _, i := range order {
		s := f.Sections[i]
		start, end := int(s.Offset), int(s.Offset+s.FileSize)
		if end <= first {
			continue
		}
		if start < last || s.Flags&elf.SHF_ALLOC != 0 || s.Addralign > 4096 || s.Addralign&(s.Addralign-1) != 0 || !zeroPadding(data[last:start]) {
			return nil, parts, fmt.Errorf("cannot compact ELF near %s", s.Name)
		}
		last = end
		hdr := headers[64*i:]
		if selected[i] {
			clear(hdr[24:40])
			continue
		}
		out = dwarfAlign(out, s.Addralign)
		le.PutUint64(hdr[24:], uint64(len(out)))
		out = append(out, data[start:end]...)
	}
	if !zeroPadding(data[last:table]) {
		return nil, parts, fmt.Errorf("unexpected bytes before section table")
	}
	out = dwarfAlign(out, 8)
	le.PutUint64(out[40:], uint64(len(out)))
	return append(out, headers...), parts, nil
}

func zeroPadding(data []byte) bool {
	for _, b := range data {
		if b != 0 {
			return false
		}
	}
	return true
}

func compressDwarfPart(raw []byte) ([]byte, error) {
	if len(raw) == 0 {
		return nil, nil
	}
	var buf bytes.Buffer
	// Elf64_Chdr followed by one complete zlib stream.
	hdr := make([]byte, 24)
	binary.LittleEndian.PutUint32(hdr, uint32(elf.COMPRESS_ZLIB))
	binary.LittleEndian.PutUint64(hdr[8:], uint64(len(raw)))
	binary.LittleEndian.PutUint64(hdr[16:], 1)
	buf.Write(hdr)
	w, err := zlib.NewWriterLevel(&buf, zlib.BestSpeed)
	if err != nil {
		return nil, err
	}
	if _, err = w.Write(raw); err != nil {
		return nil, err
	}
	if err = w.Close(); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}

func joinDwarf(data []byte, parts dwarfParts) ([]byte, error) {
	f, table, err := dwarfELF(data)
	if err != nil {
		return nil, err
	}
	le := binary.LittleEndian
	headers := bytes.Clone(data[table:])
	out := data[:table]
	for i, s := range f.Sections {
		for j, name := range dwarfNames {
			if s.Name != name {
				continue
			}
			b := parts[j]
			if len(b) == 0 && s.Offset != 0 && s.Size == 0 {
				continue
			}
			if s.Offset != 0 || s.Size != 0 || s.Flags != 0 || s.Type != elf.SHT_PROGBITS || len(b) <= 24 || le.Uint64(b) != uint64(elf.COMPRESS_ZLIB) || le.Uint64(b[8:]) == 0 || le.Uint64(b[16:]) != 1 {
				return nil, fmt.Errorf("invalid DWARF input for %s", name)
			}
			out = dwarfAlign(out, 8)
			hdr := headers[i*64:]
			le.PutUint64(hdr[8:], uint64(elf.SHF_COMPRESSED))
			le.PutUint64(hdr[24:], uint64(len(out)))
			le.PutUint64(hdr[32:], uint64(len(b)))
			le.PutUint64(hdr[48:], 8)
			out = append(out, b...)
			parts[j] = nil
		}
	}
	for i, p := range parts {
		if len(p) > 0 {
			return nil, fmt.Errorf("unexpected input for %s", dwarfNames[i])
		}
	}
	out = dwarfAlign(out, 8)
	le.PutUint64(out[40:], uint64(len(out)))
	return append(out, headers...), nil
}

// In fused mode use the very same transformations inside GoLink, for a
// byte-for-byte reference and a control for the cost of extra actions.
func prepareDwarf(path string, fused bool, files []string) error {
	data, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	compact, parts, err := splitDwarf(data)
	if err != nil {
		return err
	}
	if fused {
		for i, b := range parts {
			if parts[i], err = compressDwarfPart(b); err != nil {
				return err
			}
		}
		compact, err = joinDwarf(compact, parts)
		if err != nil {
			return err
		}
	} else {
		if len(files) == 0 || len(files)%len(parts) != 0 {
			return fmt.Errorf("expected equal numbers of outputs per DWARF section")
		}
		count := len(files) / len(parts)
		for i, p := range files {
			section := i / count
			raw := dwarfRange(dwarfNames[section], parts[section], i%count, count)
			if err = os.WriteFile(p, raw, 0666); err != nil {
				return err
			}
		}
	}
	return os.WriteFile(path, compact, 0755)
}

func dwarfCompress(args []string) error {
	if len(args) != 2 {
		return fmt.Errorf("dwarfcompress requires input and output")
	}
	data, err := os.ReadFile(args[0])
	if err != nil {
		return err
	}
	compressed, err := compressDwarfPart(data)
	if err != nil {
		return err
	}
	return os.WriteFile(args[1], compressed, 0666)
}

func dwarfPack(args []string) error {
	if len(args) <= 2 || (len(args)-2)%len(dwarfNames) != 0 {
		return fmt.Errorf("dwarfpack requires an ELF, output and all section inputs")
	}
	data, err := os.ReadFile(args[0])
	if err != nil {
		return err
	}
	var parts dwarfParts
	count := (len(args) - 2) / len(parts)
	for i := range parts {
		start := 2 + i*count
		if parts[i], err = readDwarfPart(args[start : start+count]); err != nil {
			return err
		}
	}
	out, err := joinDwarf(data, parts)
	if err != nil {
		return err
	}
	if err = os.WriteFile(args[1], out, 0755); err != nil {
		return err
	}
	return setContentBuildID(args[1])
}
