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

func saveDebugBases(paths []string, extents map[string]hostExtent) error {
	b := []byte("RDB1")
	names := debugTargets[:]
	magic := "RDB2"
	if len(paths) == len(projectedTargets) {
		names = make([]string, len(paths))
		for i, j := range projectedTargets {
			names[i] = debugTargets[j]
		}
		magic = "RDB3"
	} else if len(paths) != 1 && len(paths) != len(names) {
		return fmt.Errorf("invalid DWARF base count")
	}
	for i, name := range names {
		extent := extents[name]
		if extent.Size == 0 || extent.Start > 1<<32-1 {
			return fmt.Errorf("missing or invalid host placement for %s", name)
		}
		if len(paths) > 1 {
			b = append([]byte(magic), byte(i+1))
		}
		b = binary.LittleEndian.AppendUint32(b, uint32(extent.Start))
		if len(paths) > 1 {
			if err := os.WriteFile(paths[i], b, 0666); err != nil {
				return err
			}
		}
	}
	if len(paths) == 1 {
		return os.WriteFile(paths[0], b, 0666)
	}
	return nil
}

// RDS1 stores a tag per record. RDS2 moves it into the header of each
// destination's plan, base and patch, including for empty destinations.
// Both use pairs of uint32 (site, addend) -> (site, section offset).
func resolveDebugRefs(plan, bases []byte) ([]byte, error) {
	if len(plan) >= 4 && string(plan[:4]) == "RDS3" {
		return resolveProjected(plan, bases)
	}
	header, stride := 4, 9
	var target byte
	switch {
	case len(plan) >= 4 && string(plan[:4]) == "RDS1" && len(bases) == 4+4*len(debugTargets) && string(bases[:4]) == "RDB1":
		bases = bases[4:]
	case len(plan) >= 5 && string(plan[:4]) == "RDS2" && len(bases) == 9 && string(bases[:4]) == "RDB2" && plan[4] == bases[4] && plan[4] > 0 && int(plan[4]) <= len(debugTargets):
		header, stride, target = 5, 8, plan[4]
		bases = bases[5:]
	default:
		return nil, fmt.Errorf("invalid DWARF relocation inputs")
	}
	if (len(plan)-header)%stride != 0 {
		return nil, fmt.Errorf("truncated DWARF reference")
	}
	le := binary.LittleEndian
	out := make([]byte, header, header+8*((len(plan)-header)/stride))
	copy(out, "RDP1")
	if target != 0 {
		out[3], out[4] = '2', target
	}
	var next uint64
	for b := plan[header:]; len(b) > 0; b = b[stride:] {
		at, add := uint64(le.Uint32(b)), uint64(le.Uint32(b[4:]))
		index := 0
		if target == 0 {
			index = int(b[8]) - 1
		}
		if at < next || at > 1<<32-4 || index < 0 || index >= len(debugTargets) {
			return nil, fmt.Errorf("bad DWARF reference at %#x", at)
		}
		next = at + 4
		value := uint64(le.Uint32(bases[4*index:])) + add
		if value > 1<<32-1 {
			return nil, fmt.Errorf("DWARF reference overflow at %#x", at)
		}
		out = le.AppendUint32(out, uint32(at))
		out = le.AppendUint32(out, uint32(value))
	}
	return out, nil
}

func fillDebugRefs(info []byte, paths []string, sharded bool) error {
	if (!sharded && len(paths) != 1) || (sharded && len(paths) != len(debugTargets)) {
		return fmt.Errorf("inconsistent DWARF patch inputs")
	}
	var touched []byte
	if sharded {
		touched = make([]byte, (len(info)+7)/8)
	}
	for i, path := range paths {
		b, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		if !sharded {
			return applyDebugRefs(info, b)
		}
		if len(b) < 5 || string(b[:4]) != "RDP2" || b[4] != byte(i+1) {
			return fmt.Errorf("invalid DWARF patch for %s", debugTargets[i])
		}
		if err := applyDebugRecords(info, b[5:], touched); err != nil {
			return err
		}
	}
	return nil
}

func applyDebugRefs(info, b []byte) error {
	if len(b) < 4 || string(b[:4]) != "RDP1" {
		return fmt.Errorf("invalid DWARF relocation patch")
	}
	return applyDebugRecords(info, b[4:], nil)
}

func applyDebugRecords(info, b, touched []byte) error {
	if len(b)%8 != 0 {
		return fmt.Errorf("truncated DWARF relocation patch")
	}
	if len(b) == 0 {
		return nil
	}
	return writeDebugRecords(info, b, b[4:], 8, touched)
}

// Legacy records interleave sites and values. Projected records use
// two dense streams joined by ordinal.
func writeDebugRecords(info, sites, values []byte, stride int, touched []byte) error {
	var next uint64
	for i := 0; i < len(sites); i += stride {
		at := uint64(binary.LittleEndian.Uint32(sites[i:]))
		if at < next || at+4 > uint64(len(info)) || binary.LittleEndian.Uint32(info[at:]) != 0 {
			return fmt.Errorf("invalid DWARF relocation site %#x", at)
		}
		next = at + 4
		// Different destinations may be interleaved and zero is a valid result.
		if touched != nil {
			for pos := at; pos < next; pos++ {
				bit := byte(1 << (pos % 8))
				if touched[pos/8]&bit != 0 {
					return fmt.Errorf("overlapping DWARF relocation at %#x", at)
				}
				touched[pos/8] |= bit
			}
		}
		copy(info[at:next], values[i:i+4])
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

// Indices into debugTargets. The final three are prefix partitions.
var projectedTargets = [...]int{0, 1, 2, 3, 4, 5, 0, 3, 4}

// RDS3 carries one uint32 addend per record. Write sites are intentionally
// absent from the action key. Site order is preserved within each partition.
func resolveProjected(plan, base []byte) ([]byte, error) {
	if len(plan) < 5 || string(plan[:4]) != "RDS3" || (len(plan)-5)%4 != 0 || len(base) != 9 || string(base[:4]) != "RDB3" || plan[4] != base[4] || plan[4] == 0 || int(plan[4]) > len(projectedTargets) {
		return nil, fmt.Errorf("invalid projected DWARF inputs")
	}
	le := binary.LittleEndian
	offset := le.Uint32(base[5:])
	out := make([]byte, len(plan))
	copy(out, "RDP3")
	out[4] = plan[4]
	for i := 5; i < len(plan); i += 4 {
		v := le.Uint32(plan[i:]) + offset
		if v < offset {
			return nil, fmt.Errorf("projected DWARF overflow")
		}
		le.PutUint32(out[i:], v)
	}
	return out, nil
}

func fillProjected(info []byte, paths []string) error {
	if len(paths) != 1+len(projectedTargets) {
		return fmt.Errorf("incomplete projected DWARF patches")
	}
	sites, err := os.ReadFile(paths[0])
	if err != nil {
		return err
	}
	if len(sites) < 4 || string(sites[:4]) != "RSP1" {
		return fmt.Errorf("invalid DWARF sites")
	}
	sites = sites[4:]
	touched := make([]byte, (len(info)+7)/8)
	for i, path := range paths[1:] {
		patch, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		if len(sites) < 4 || len(patch) < 5 || string(patch[:4]) != "RDP3" || patch[4] != byte(i+1) || uint64(len(patch)-5) != 4*uint64(binary.LittleEndian.Uint32(sites)) || len(patch)-5 > len(sites)-4 {
			return fmt.Errorf("invalid DWARF partition %d", i)
		}
		n := len(patch) - 5
		if err := writeDebugRecords(info, sites[4:4+n], patch[5:], 4, touched); err != nil {
			return err
		}
		sites = sites[4+n:]
	}
	if len(sites) != 0 {
		return fmt.Errorf("excess DWARF sites")
	}
	return nil
}
