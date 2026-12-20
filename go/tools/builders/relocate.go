// Copyright 2026 The Bazel Authors. All rights reserved.
// Licensed under the Apache License, Version 2.0 (the "License").

package main

import (
	"bytes"
	"debug/elf"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"os"
)

const relocShards = 12

// RGR1: shard index, then repetitions of site, target and signed addend.
// RGP1: shard index, then pairs of site and signed displacement.
// All addresses are relative to the beginning of the Go object's .text.
func resolveRel32(plan []byte) ([]byte, error) {
	le := binary.LittleEndian
	if len(plan) < 8 || string(plan[:4]) != "RGR1" || (len(plan)-8)%16 != 0 || le.Uint32(plan[4:]) >= relocShards {
		return nil, fmt.Errorf("invalid Go relocation plan")
	}
	out := make([]byte, 8, 8+(len(plan)-8)/2)
	copy(out, "RGP1")
	copy(out[4:], plan[4:8])
	var next int64
	for b := plan[8:]; len(b) > 0; b = b[16:] {
		at, target, add := int64(le.Uint32(b)), int64(le.Uint32(b[4:])), int64(le.Uint64(b[8:]))
		if at < next {
			return nil, fmt.Errorf("unordered Go relocation at %#x", at)
		}
		next = at + 4
		value := target + add - next
		if value != int64(int32(value)) {
			return nil, fmt.Errorf("rel32 overflow at %#x", at)
		}
		out = le.AppendUint32(out, uint32(at))
		out = le.AppendUint32(out, uint32(value))
	}
	return out, nil
}

func relocateText(args []string) error {
	if len(args) != 2 {
		return fmt.Errorf("relocate requires input and output")
	}
	b, err := os.ReadFile(args[0])
	if err != nil {
		return err
	}
	out, err := resolveRel32(b)
	if err != nil {
		return err
	}
	return os.WriteFile(args[1], out, 0666)
}

func applyRel32(text []byte, b []byte, index int, touched []byte) error {
	le := binary.LittleEndian
	if len(b) < 8 || string(b[:4]) != "RGP1" || int(le.Uint32(b[4:])) != index || len(b)%8 != 0 {
		return fmt.Errorf("invalid Go relocation patch %d", index)
	}
	for b = b[8:]; len(b) > 0; b = b[8:] {
		at := uint64(le.Uint32(b))
		if at+4 > uint64(len(text)) {
			return fmt.Errorf("overlapping or out-of-range Go relocation at %#x", at)
		}
		// Endpoints can group writes to adjacent instructions in different
		// shards. Mark all four bytes to detect even partial overlaps.
		for pos := at; pos < at+4; pos++ {
			bit := byte(1 << (pos % 8))
			if touched[pos/8]&bit != 0 {
				return fmt.Errorf("overlapping relocation at %#x", at)
			}
			touched[pos/8] |= bit
		}
		copy(text[at:at+4], b[4:8])
	}
	return nil
}

// Never modify a Bazel input, even under the local execution strategy.
func patchGoObject(input, output string, patches []string, fill, dwarfPatch string) error {
	data, err := os.ReadFile(input)
	if err != nil {
		return err
	}
	f, err := elf.NewFile(bytes.NewReader(data))
	if err != nil {
		return err
	}
	defer f.Close()
	sec := f.Section(".text")
	if f.Type != elf.ET_REL || f.Machine != elf.EM_X86_64 || sec == nil || sec.Type != elf.SHT_PROGBITS || sec.Flags&elf.SHF_COMPRESSED != 0 || sec.Offset > uint64(len(data)) || sec.Size > uint64(len(data))-sec.Offset {
		return fmt.Errorf("invalid Go object text section")
	}
	text := data[sec.Offset : sec.Offset+sec.Size]
	if fill != "" {
		b, err := os.ReadFile(fill)
		if err != nil {
			return err
		}
		if err = applyInstructions(text, b); err != nil {
			return err
		}
		if dwarfPatch != "" {
			patch, err := os.ReadFile(dwarfPatch)
			if err != nil {
				return err
			}
			sec := f.Section(".debug_info")
			if sec == nil || sec.Type != elf.SHT_PROGBITS || sec.Flags&elf.SHF_COMPRESSED != 0 || sec.Offset > uint64(len(data)) || sec.Size > uint64(len(data))-sec.Offset {
				return fmt.Errorf("invalid Go object debug section")
			}
			if err = applyConstants(data[sec.Offset:sec.Offset+sec.Size], patch); err != nil {
				return err
			}
		}
		return os.WriteFile(output, data, 0600)
	}
	touched := make([]byte, (len(text)+7)/8)
	for i, path := range patches {
		b, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		if err = applyRel32(text, b, i, touched); err != nil {
			return err
		}
	}
	return os.WriteFile(output, data, 0600)
}

// RGT1 records are sorted by go.o .text offset. Only zero holes can be
// filled. The SDK has already written all relocation fields.
func applyInstructions(text, b []byte) error {
	return fillInstructions(text, b, nil)
}

// Even a zero displacement occupies four bytes. Do not rely on its value
// to detect an instruction patch overlapping a deferred relocation.
func fillInstructions(text, b, touched []byte) error {
	if len(b) < 4 || string(b[:4]) != "RGT1" {
		return fmt.Errorf("invalid instruction patch")
	}
	var next uint64
	for b = b[4:]; len(b) > 0; {
		if len(b) < 8 {
			return fmt.Errorf("short instruction patch")
		}
		off, n := uint64(binary.LittleEndian.Uint32(b)), uint64(binary.LittleEndian.Uint32(b[4:]))
		b = b[8:]
		if n == 0 || off < next || off+n > uint64(len(text)) || n > uint64(len(b)) {
			return fmt.Errorf("invalid instruction span at %#x", off)
		}
		next = off + n
		for i, v := range text[off:next] {
			pos := off + uint64(i)
			if touched != nil && touched[pos/8]&(1<<(pos%8)) != 0 {
				return fmt.Errorf("instruction patch overlaps relocation at %#x", pos)
			}
			if v != 0 {
				return fmt.Errorf("nonzero instruction template at %#x", off)
			}
		}
		copy(text[off:next], b[:n])
		b = b[n:]
	}
	return nil
}

// Validate the pinned DW_ABRV_INT_CONSTANT, name, four-byte type field
// position and padded signed LEB128 hole before touching .debug_info.
func applyConstants(info, patch []byte) error {
	var entries []struct {
		Name   string
		Offset uint64
		Value  []byte
	}
	if err := json.Unmarshal(patch, &entries); err != nil {
		return err
	}
	if entries == nil {
		return fmt.Errorf("missing DWARF patch list")
	}
	var next uint64
	for _, p := range entries {
		n := uint64(len(p.Value))
		off := p.Offset
		prefix := uint64(1 + len(p.Name) + 1 + 4)
		if n == 0 || n > 10 || p.Name == "" || off < prefix || off-prefix < next || off > uint64(len(info)) || n > uint64(len(info))-off ||
			info[off-prefix] != 11 || string(info[off-prefix+1:off-5]) != p.Name || info[off-5] != 0 {
			return fmt.Errorf("invalid DWARF constant at %#x", off)
		}
		for i, v := range p.Value {
			var expected byte
			if i < len(p.Value)-1 {
				expected = 0x80
			}
			if info[off+uint64(i)] != expected || v&0x80 != expected || (i == 9 && v != 0 && v != 0x7f) {
				return fmt.Errorf("invalid DWARF signed LEB128 at %#x", off)
			}
		}
		next = off + n
		copy(info[off:next], p.Value)
	}
	return nil
}
