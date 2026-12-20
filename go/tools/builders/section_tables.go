// Copyright 2026 The Bazel Authors. All rights reserved.
// Licensed under the Apache License, Version 2.0 (the "License").

package main

import (
	"debug/elf"
	"encoding/binary"
	"fmt"
	"os"
)

// Same order as sectionTag in the pinned SDK overlay. Only section-relative
// starts affect the arithmetic. Sizes are validated at map capture instead.
var debugTargets = [...]string{".debug_info", ".debug_abbrev", ".debug_line", ".debug_rnglists", ".debug_loclists", ".debug_addr"}

func saveDebugBases(path string, extents map[string]hostExtent) error {
	b := []byte("RDB1")
	for _, name := range debugTargets {
		extent := extents[name]
		if extent.Size == 0 || extent.Start > 1<<32-1 {
			return fmt.Errorf("missing or invalid host placement for %s", name)
		}
		b = binary.LittleEndian.AppendUint32(b, uint32(extent.Start))
	}
	return os.WriteFile(path, b, 0666)
}

// RDS1: uint32 site, uint32 section-relative target, byte section tag.
// RDP1: uint32 site, uint32 final section offset.
func resolveDebugRefs(plan, bases []byte) ([]byte, error) {
	if len(bases) != 4+4*len(debugTargets) || string(bases[:4]) != "RDB1" || len(plan) < 4 || string(plan[:4]) != "RDS1" || (len(plan)-4)%9 != 0 {
		return nil, fmt.Errorf("invalid DWARF relocation inputs")
	}
	le := binary.LittleEndian
	out := make([]byte, 4, 4+8*((len(plan)-4)/9))
	copy(out, "RDP1")
	var next uint64
	for b := plan[4:]; len(b) > 0; b = b[9:] {
		at, add, tag := uint64(le.Uint32(b)), uint64(le.Uint32(b[4:])), int(b[8])
		if at < next || at > 1<<32-4 || tag < 1 || tag > len(debugTargets) {
			return nil, fmt.Errorf("bad DWARF reference at %#x", at)
		}
		next = at + 4
		value := uint64(le.Uint32(bases[4*tag:])) + add
		if value > 1<<32-1 {
			return nil, fmt.Errorf("DWARF reference overflow at %#x", at)
		}
		out = le.AppendUint32(out, uint32(at))
		out = le.AppendUint32(out, uint32(value))
	}
	return out, nil
}

func applyDebugRefs(info, b []byte) error {
	if len(b) < 4 || string(b[:4]) != "RDP1" || (len(b)-4)%8 != 0 {
		return fmt.Errorf("invalid DWARF relocation patch")
	}
	var next uint64
	for b = b[4:]; len(b) > 0; b = b[8:] {
		at := uint64(binary.LittleEndian.Uint32(b))
		if at < next || at+4 > uint64(len(info)) || binary.LittleEndian.Uint32(info[at:]) != 0 {
			return fmt.Errorf("invalid DWARF relocation site %#x", at)
		}
		next = at + 4
		copy(info[at:next], b[4:8])
	}
	return nil
}

func dwarfRelocate(args []string) error {
	if len(args) != 3 {
		return fmt.Errorf("dwarfrelocate requires plan, bases and output")
	}
	plan, err := os.ReadFile(args[0])
	if err != nil {
		return err
	}
	bases, err := os.ReadFile(args[1])
	if err != nil {
		return err
	}
	b, err := resolveDebugRefs(plan, bases)
	if err != nil {
		return err
	}
	return os.WriteFile(args[2], b, 0666)
}

// The pinned amd64 runtime probes one 4 KiB bucket, then one 256-byte
// subbucket. Each subbucket stores the index of the function covering its
// first byte relative to the bucket's base. The last bucket can be short.
func buildPC(plan []byte) ([]byte, error) {
	if len(plan) < 16 || string(plan[:4]) != "RPC1" || len(plan)%8 != 0 {
		return nil, fmt.Errorf("invalid PC plan")
	}
	le := binary.LittleEndian
	end := uint64(le.Uint32(plan[4:]))
	funcs := plan[8:]
	n := len(funcs) / 8
	if end == 0 || le.Uint32(funcs) != 0 {
		return nil, fmt.Errorf("invalid PC extent")
	}
	out := []byte("RPT1")
	out = le.AppendUint32(out, uint32(n*8+4))
	var loc, prev uint64
	for i := 0; i < n; i++ {
		pc := uint64(le.Uint32(funcs[i*8:]))
		delta := uint64(le.Uint32(funcs[i*8+4:]))
		loc += delta
		if pc >= end || (i > 0 && pc <= prev) || delta == 0 || loc%8 != 0 || loc > 1<<32-1 || (i == 0 && loc != uint64(n*8+8)) {
			return nil, fmt.Errorf("invalid PC entry %d", i)
		}
		out = le.AppendUint32(out, uint32(pc))
		out = le.AppendUint32(out, uint32(loc))
		prev = pc
	}
	out = le.AppendUint32(out, uint32(end))
	i, base := 0, 0
	for pc := uint64(0); pc < end; pc += 256 {
		for i+1 < n && uint64(le.Uint32(funcs[(i+1)*8:])) <= pc {
			i++
		}
		if pc%4096 == 0 {
			base = i
			out = le.AppendUint32(out, uint32(base))
		}
		if i-base > 255 {
			return nil, fmt.Errorf("PC bucket index overflow")
		}
		out = append(out, byte(i-base))
	}
	return out, nil
}

func pcTables(args []string) error {
	if len(args) != 2 {
		return fmt.Errorf("pctables requires plan and output")
	}
	plan, err := os.ReadFile(args[0])
	if err != nil {
		return err
	}
	b, err := buildPC(plan)
	if err != nil {
		return err
	}
	return os.WriteFile(args[1], b, 0666)
}

func applyPC(section, sites, b []byte) error {
	le := binary.LittleEndian
	if len(sites) != 20 || string(sites[:4]) != "RPS1" || len(b) < 8 || string(b[:4]) != "RPT1" || le.Uint32(b[4:]) != le.Uint32(sites[8:]) {
		return fmt.Errorf("invalid PC table header")
	}
	b = b[8:]
	var first hostExtent
	for p := sites[4:]; len(p) > 0; p = p[8:] {
		place := hostExtent{uint64(le.Uint32(p)), uint64(le.Uint32(p[4:]))}
		target, err := place.slice(section)
		if err != nil || len(target) > len(b) || !zeroPadding(target) || (first.Size > 0 && place.Start < first.Start+first.Size && first.Start < place.Start+place.Size) {
			return fmt.Errorf("invalid PC destination %+v", place)
		}
		copy(target, b[:place.Size])
		b = b[place.Size:]
		first = place
	}
	if len(b) != 0 {
		return fmt.Errorf("excess PC data")
	}
	return nil
}

func fillPC(data []byte, f *elf.File, pc hostExtent, paths []string) error {
	sec := f.Section(".gopclntab")
	if sec == nil || sec.Flags != elf.SHF_ALLOC || sec.Type != elf.SHT_PROGBITS {
		return fmt.Errorf("unsupported gopclntab")
	}
	raw, err := (hostExtent{sec.Offset, sec.FileSize}).slice(data)
	if err != nil {
		return err
	}
	target, err := pc.slice(raw)
	if err != nil {
		return err
	}
	sites, err := os.ReadFile(paths[0])
	if err != nil {
		return err
	}
	patch, err := os.ReadFile(paths[1])
	if err != nil {
		return err
	}
	return applyPC(target, sites, patch)
}
