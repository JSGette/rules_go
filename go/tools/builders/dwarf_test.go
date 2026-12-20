package main

import (
	"bytes"
	"compress/zlib"
	"debug/elf"
	"encoding/binary"
	"io"
	"math/rand"
	"os"
	"path/filepath"
	"testing"
)

// Three sections and no program headers. The name table follows .debug_info
// so splitting the file must update its offset without changing section indices.
func dwarfFixture(t *testing.T) []byte {
	t.Helper()
	var b bytes.Buffer
	write := func(v any) {
		if err := binary.Write(&b, binary.LittleEndian, v); err != nil {
			t.Fatal(err)
		}
	}
	names := "\x00.debug_info\x00.shstrtab\x00"
	raw := bytes.Repeat([]byte("abcd"), 512)
	off := (64 + len(raw) + len(names) + 7) &^ 7
	h := elf.Header64{Type: uint16(elf.ET_EXEC), Machine: uint16(elf.EM_X86_64), Version: 1, Ehsize: 64, Shoff: uint64(off), Shentsize: 64, Shnum: 3, Shstrndx: 2}
	copy(h.Ident[:], elf.ELFMAG+"\x02\x01\x01")
	write(h)
	b.Write(raw)
	b.WriteString(names)
	b.Write(make([]byte, off-b.Len()))
	write(elf.Section64{})
	write(elf.Section64{Name: 1, Type: uint32(elf.SHT_PROGBITS), Off: 64, Size: uint64(len(raw)), Addralign: 1})
	write(elf.Section64{Name: 13, Type: uint32(elf.SHT_STRTAB), Off: uint64(64 + len(raw)), Size: uint64(len(names)), Addralign: 1})
	return b.Bytes()
}

func TestDwarfRoundTrip(t *testing.T) {
	raw := dwarfFixture(t)
	if p := os.Getenv("DWARF_FIXTURE"); p != "" {
		var err error
		raw, err = os.ReadFile(p)
		if err != nil {
			t.Fatal(err)
		}
	}
	compact, parts, err := splitDwarf(raw)
	if err != nil {
		t.Fatal(err)
	}
	if len(compact) >= len(raw) || len(parts[0]) == 0 {
		t.Fatal("did not extract debug_info")
	}
	dir := t.TempDir()
	write := func(name string, b []byte) string {
		path := filepath.Join(dir, name)
		if err := os.WriteFile(path, b, 0755); err != nil {
			t.Fatal(err)
		}
		return path
	}
	fused := write("fused", raw)
	if err := prepareDwarf(fused, true, nil); err != nil {
		t.Fatal(err)
	}
	args := []string{write("base", compact), filepath.Join(dir, "joined")}
	for i, b := range parts {
		path := write(dwarfNames[i], b)
		if err := dwarfCompress([]string{path, path + ".z"}); err != nil {
			t.Fatal(err)
		}
		args = append(args, path+".z")
	}
	if err := dwarfPack(args); err != nil {
		t.Fatal(err)
	}
	a, err := os.ReadFile(fused)
	if err != nil {
		t.Fatal(err)
	}
	b, err := os.ReadFile(args[1])
	if err != nil || !bytes.Equal(a, b) {
		t.Fatalf("fused and split differ: %v", err)
	}
	f, err := elf.NewFile(bytes.NewReader(raw))
	if err != nil {
		t.Fatal(err)
	}
	g, err := elf.NewFile(bytes.NewReader(b))
	if err != nil {
		t.Fatal(err)
	}
	if len(f.Sections) != len(g.Sections) {
		t.Fatal("section count changed")
	}
	for i, s := range f.Sections {
		if s.Type == elf.SHT_NOBITS {
			continue
		}
		in, e := s.Data()
		out, e2 := g.Sections[i].Data()
		if e != nil || e2 != nil || s.Name != g.Sections[i].Name || !bytes.Equal(in, out) {
			t.Fatalf("section %q changed: %v %v", s.Name, e, e2)
		}
	}
}

func TestDwarfRejectMalformed(t *testing.T) {
	b := dwarfFixture(t)
	if _, _, err := splitDwarf(b[:len(b)-1]); err == nil {
		t.Fatal("accepted truncated section table")
	}
	compact, _, err := splitDwarf(b)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := joinDwarf(compact, dwarfParts{}); err == nil {
		t.Fatal("accepted missing debug section")
	}
	binary.LittleEndian.PutUint64(b[len(b)-128+8:], uint64(elf.SHF_ALLOC))
	if _, _, err := splitDwarf(b); err == nil {
		t.Fatal("accepted allocated debug section")
	}
}

func TestDwarfFragments(t *testing.T) {
	for _, n := range []int{0, 1, 5, 6, 7, 4095, 65520, 65521, 65522, 65535, 65536, 65537, 98304, 98305, 516738, 4195000} {
		raw := make([]byte, n)
		rand.New(rand.NewSource(int64(n))).Read(raw)
		for _, section := range []string{".debug_info", ".debug_loclists"} {
			var pieces [][]byte
			for i := range 6 {
				p := dwarfRange(section, raw, i, 6)
				b, err := compressDwarfBlock(p)
				if err != nil {
					t.Fatal(err)
				}
				pieces = append(pieces, b)
			}
			compressed, err := joinDwarfBlocks(pieces)
			if err != nil {
				t.Fatal(err)
			}
			if n == 0 {
				if len(compressed) != 0 {
					t.Fatal("expected empty section")
				}
				continue
			}
			if binary.LittleEndian.Uint64(compressed[8:]) != uint64(n) {
				t.Fatalf("bad length for %d", n)
			}
			stream := bytes.NewReader(compressed[24:])
			reader, err := zlib.NewReader(stream)
			if err != nil {
				t.Fatal(err)
			}
			out, err := io.ReadAll(reader)
			if err != nil || !bytes.Equal(raw, out) || stream.Len() != 0 {
				t.Fatalf("%s, n=%d: %v, trailing=%d", section, n, err, stream.Len())
			}
			if err := reader.Close(); err != nil {
				t.Fatal(err)
			}
		}
	}
}

func TestDwarfBadBlock(t *testing.T) {
	b, err := compressDwarfBlock([]byte("sample"))
	if err != nil {
		t.Fatal(err)
	}
	for _, bad := range [][]byte{nil, b[:11], b[:len(b)-1], make([]byte, 12)} {
		if _, err := joinDwarfBlocks([][]byte{bad}); err == nil {
			t.Fatal("accepted malformed block")
		}
	}
}

func TestHostPlacements(t *testing.T) {
	section := func(name string, addr, size uint64) *elf.Section {
		return &elf.Section{SectionHeader: elf.SectionHeader{Name: name, Addr: addr, Size: size}}
	}
	binary := &elf.File{Sections: []*elf.Section{section(".text", 0x4000, 32), section(".debug_info", 0, 200)}}
	obj := &elf.File{Sections: []*elf.Section{section(".text", 0, 16), section(".debug_info", 0, 100)}}
	lines := " .text 0x4010 0x10 tree/go.o\n .debug_info 0x08 0x64 tree/go.o\n"
	got, err := hostPlacements([]byte(lines), "tree/go.o", binary, obj)
	if err != nil || got.Text != (hostExtent{16, 16}) || got.Info != (hostExtent{8, 100}) {
		t.Fatalf("%+v %v", got, err)
	}
	for _, bad := range []string{"", lines + lines, " .text 0x4020 0x10 tree/go.o\n .debug_info 0x08 0x64 tree/go.o\n", " .text 0x4000 8 tree/go.o\n .debug_info 0x08 0x64 tree/go.o\n"} {
		if _, err := hostPlacements([]byte(bad), "tree/go.o", binary, obj); err == nil {
			t.Errorf("accepted %q", bad)
		}
	}
	if _, err := (hostExtent{^uint64(0), 4}).slice([]byte{1}); err == nil {
		t.Fatal("overflowing contribution accepted")
	}
}

func TestRepackHostInfo(t *testing.T) {
	raw := bytes.Repeat([]byte("abcd"), 512)
	first, err := compressDwarfPart(raw)
	if err != nil {
		t.Fatal(err)
	}
	// Put a string table after the compressed section.
	data := dwarfFixture(t)
	le := binary.LittleEndian
	oldTable := le.Uint64(data[40:])
	oldNames := le.Uint64(data[oldTable+2*64+24:])
	head := bytes.Clone(data[oldTable:])
	le.PutUint64(head[64+8:], uint64(elf.SHF_COMPRESSED))
	le.PutUint64(head[64+32:], uint64(len(first)))
	le.PutUint64(head[64+48:], 8)
	le.PutUint64(head[128+24:], uint64(64+len(first)))
	names := data[oldNames : oldNames+le.Uint64(head[128+32:])]
	data = dwarfAlign(append(append(bytes.Clone(data[:64]), first...), names...), 8)
	le.PutUint64(data[40:], uint64(len(data)))
	data = append(data, head...)
	if _, err = repackInfo(data, first[:12]); err == nil {
		t.Fatal("short header accepted")
	}
	rand.New(rand.NewSource(11)).Read(raw)
	second, err := compressDwarfPart(raw)
	if err != nil {
		t.Fatal(err)
	}
	grown, err := repackInfo(data, second)
	if err != nil {
		t.Fatal(err)
	}
	f, _, err := dwarfELF(grown)
	if err != nil {
		t.Fatal(err)
	}
	decoded, err := f.Section(".debug_info").Data()
	if err != nil || !bytes.Equal(decoded, raw) {
		t.Fatalf("invalid debug round trip: %v", err)
	}
	back, err := repackInfo(grown, first)
	if err != nil || !bytes.Equal(back, data) {
		t.Fatalf("ELF mismatch on shrink: %v", err)
	}
}

// Use a raw GoHostLink output, before FIPS and Go content ID rewriting.
func TestHostBuildID(t *testing.T) {
	path := os.Getenv("ELF_TEMPLATE_FIXTURE")
	if path == "" {
		t.Skip("set ELF_TEMPLATE_FIXTURE to a .host.elf output")
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	if err = hostID(raw, true); err != nil {
		t.Fatal(err)
	}
	orig := bytes.Clone(raw)
	f, _, err := dwarfELF(raw)
	if err != nil {
		t.Fatal(err)
	}
	offset := f.Section(".text").Offset
	raw[offset] ^= 1
	if hostID(raw, true) == nil {
		t.Fatal("accepted a stale GNU build ID")
	}
	if err = hostID(raw, false); err != nil {
		t.Fatal(err)
	}
	if err = hostID(raw, true); err != nil {
		t.Fatal(err)
	}
	raw[offset] ^= 1
	if err = hostID(raw, false); err != nil || !bytes.Equal(raw, orig) {
		t.Fatalf("GNU ID differs from host link after round trip: %v", err)
	}
}
