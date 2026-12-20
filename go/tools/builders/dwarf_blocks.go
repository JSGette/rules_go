// Copyright 2026 The Bazel Authors. All rights reserved.
// Licensed under the Apache License, Version 2.0 (the "License").

package main

import (
	"bytes"
	"compress/flate"
	"debug/elf"
	"encoding/binary"
	"fmt"
	"hash/adler32"
	"os"
)

// Equal-size ranges rounded to 16 KiB keep boundaries stable under small
// changes. Put the varying range first for location lists, which may have
// a stable suffix after an insertion. The number of outputs is static.
func dwarfRange(name string, raw []byte, index, count int) []byte {
	const alignment = 16 << 10
	width := (len(raw)/count + alignment - 1) / alignment * alignment
	if width*(count-1) >= len(raw) {
		width = len(raw) / count
	}
	if name == ".debug_loclists" {
		end := len(raw) - (count-1-index)*width
		if index == 0 {
			return raw[:end]
		}
		return raw[end-width : end]
	}
	start := index * width
	if index == count-1 {
		return raw[start:]
	}
	return raw[start : start+width]
}

// The private record is [uncompressed length u64, Adler-32 u32, raw
// DEFLATE]. Flush emits a byte-aligned nonterminal sync marker. Closing
// the writer here would terminate the stream before the next record.
func compressDwarfBlock(raw []byte) ([]byte, error) {
	var out bytes.Buffer
	var header [12]byte
	binary.LittleEndian.PutUint64(header[:], uint64(len(raw)))
	binary.LittleEndian.PutUint32(header[8:], adler32.Checksum(raw))
	out.Write(header[:])
	if len(raw) == 0 {
		return out.Bytes(), nil
	}
	w, err := flate.NewWriter(&out, flate.BestSpeed)
	if err != nil {
		return nil, err
	}
	if _, err = w.Write(raw); err != nil {
		return nil, err
	}
	if err = w.Flush(); err != nil {
		return nil, err
	}
	return out.Bytes(), nil
}

// RFC 1950 initializes the low sum at one. Each byte of the right-hand
// range adds the left sum minus that initial one to the high sum.
func appendAdler(left, right uint32, n uint64) uint32 {
	const mod = 65521
	a := (uint64(left&0xffff) + mod - 1) % mod
	low := (a + uint64(right&0xffff)) % mod
	high := (uint64(left>>16) + uint64(right>>16) + a*(n%mod)) % mod
	return uint32(high<<16 | low)
}

func joinDwarfBlocks(blocks [][]byte) ([]byte, error) {
	le := binary.LittleEndian
	var size uint64
	checksum := uint32(1)
	// Elf64_Chdr, then a single RFC 1950 stream with no preset dictionary.
	out := make([]byte, 24)
	le.PutUint32(out, uint32(elf.COMPRESS_ZLIB))
	le.PutUint64(out[16:], 1)
	out = append(out, 0x78, 0x01)
	for _, b := range blocks {
		if len(b) < 12 {
			return nil, fmt.Errorf("truncated DWARF block header")
		}
		n, sum, body := le.Uint64(b), le.Uint32(b[8:]), b[12:]
		if n == 0 {
			if sum != 1 || len(body) != 0 {
				return nil, fmt.Errorf("invalid empty DWARF block")
			}
			continue
		}
		if n > ^uint64(0)-size || !bytes.HasSuffix(body, []byte{0, 0, 0xff, 0xff}) {
			return nil, fmt.Errorf("invalid DWARF block extent or flush marker")
		}
		size += n
		checksum = appendAdler(checksum, sum, n)
		out = append(out, body...)
	}
	if size == 0 {
		return nil, nil
	}
	le.PutUint64(out[8:], size)
	// One final empty stored block followed by the big-endian zlib trailer.
	out = append(out, 1, 0, 0, 0xff, 0xff)
	return binary.BigEndian.AppendUint32(out, checksum), nil
}

func dwarfDeflate(args []string) error {
	if len(args) != 2 {
		return fmt.Errorf("dwarfdeflate requires input and output")
	}
	data, err := os.ReadFile(args[0])
	if err != nil {
		return err
	}
	b, err := compressDwarfBlock(data)
	if err != nil {
		return err
	}
	return os.WriteFile(args[1], b, 0666)
}

func readDwarfPart(paths []string) ([]byte, error) {
	if len(paths) == 1 {
		return os.ReadFile(paths[0])
	}
	blocks := make([][]byte, len(paths))
	for j, p := range paths {
		b, err := os.ReadFile(p)
		if err != nil {
			return nil, err
		}
		blocks[j] = b
	}
	return joinDwarfBlocks(blocks)
}
