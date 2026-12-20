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

func TestDeferredSections(t *testing.T) {
	le := binary.LittleEndian
	words := func(header string, values ...uint32) []byte {
		b := []byte(header)
		for _, v := range values {
			b = le.AppendUint32(b, v)
		}
		return b
	}
	bases := words("RDB1", 196, 102, 248, 33, 0, 0)
	refs := append(words("RDS1", 1, 16), byte(1))
	refs = append(refs, append(words("", 6, 4), byte(4))...)
	patch, err := resolveDebugRefs(refs, bases)
	if err != nil || !bytes.Equal(patch, words("RDP1", 1, 212, 6, 37)) {
		t.Fatalf("DWARF resolve: %x %v", patch, err)
	}
	info := make([]byte, 10)
	if err = applyDebugRefs(info, patch); err != nil || le.Uint32(info[1:]) != 212 || le.Uint32(info[6:]) != 37 {
		t.Fatalf("DWARF apply: %x %v", info, err)
	}
	if applyDebugRefs(info, patch) == nil || applyDebugRefs(make([]byte, 9), patch) == nil {
		t.Fatal("accepted duplicate or out of bounds reference")
	}
	for _, bad := range [][]byte{refs[:7], append(words("RDS1", 0, 1), 0), append(words("RDS1", 0, 1), 7), append(words("RDS1", 0, ^uint32(0)), 1), append(bytes.Clone(refs), refs[4:]...)} {
		if _, err := resolveDebugRefs(bad, bases); err == nil {
			t.Errorf("accepted invalid plan %x", bad)
		}
	}

	// A function starting exactly on a subbucket and one crossing the 4 KiB
	// boundary. The last bucket contains only two entries.
	pc := words("RPC1", 4400, 0, 32, 256, 64, 4300, 48)
	table, err := buildPC(pc)
	if err != nil {
		t.Fatal(err)
	}
	want := words("RPT1", 28, 0, 32, 256, 96, 4300, 144, 4400, 0)
	want = append(want, 0)
	want = append(want, bytes.Repeat([]byte{1}, 15)...)
	want = append(want, 1, 0, 0, 0, 0, 1)
	if !bytes.Equal(table, want) {
		t.Fatalf("PC table %x, want %x", table, want)
	}
	sites := words("RPS1", 40, 28, 4, 26)
	target := make([]byte, 68)
	if err = applyPC(target, sites, table); err != nil || !bytes.Equal(target[40:], table[8:36]) || !bytes.Equal(target[4:30], table[36:]) {
		t.Fatalf("PC write: %x %v", target, err)
	}
	for _, bad := range [][]byte{sites[:12], words("RPS1", 4, 28, 28, 26), words("RPS1", 2, 28, 48, 26)} {
		if applyPC(make([]byte, 68), bad, table) == nil {
			t.Errorf("accepted invalid sites %x", bad)
		}
	}
	for _, bad := range [][]byte{pc[:12], words("RPC1", 4, 4, 16), words("RPC1", 4, 0, 24), words("RPC1", 40, 0, 24, 0, 48)} {
		if _, err = buildPC(bad); err == nil {
			t.Errorf("accepted invalid PC plan %x", bad)
		}
	}
}

func TestDebugDestinations(t *testing.T) {
	dir := t.TempDir()
	le := binary.LittleEndian
	extents := map[string]hostExtent{}
	var paths, patches []string
	for i, name := range debugTargets {
		extents[name] = hostExtent{uint64(i * 100), 200}
		paths = append(paths, filepath.Join(dir, name+".base"))
		patches = append(patches, filepath.Join(dir, name+".patch"))
	}
	if err := saveDebugBases(paths, extents); err != nil {
		t.Fatal(err)
	}
	for i, name := range debugTargets {
		tag := byte(i + 1)
		base, err := os.ReadFile(paths[i])
		if err != nil {
			t.Fatal(err)
		}
		plan := append([]byte("RDS2"), tag)
		switch name {
		case ".debug_info":
			plan = le.AppendUint32(plan, 7)
			plan = le.AppendUint32(plan, 0)
		case ".debug_line":
			plan = le.AppendUint32(plan, 2)
			plan = le.AppendUint32(plan, 12)
		}
		patch, err := resolveDebugRefs(plan, base)
		if err != nil || len(patch) != len(plan) || !bytes.Equal(patch[:5], append([]byte("RDP2"), tag)) {
			t.Fatalf("destination %s: %x %v", name, patch, err)
		}
		if err := os.WriteFile(patches[i], patch, 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := resolveDebugRefs(append(plan, 0), base); err == nil {
			t.Fatal("accepted truncated plan")
		}
		maxAdd := le.AppendUint32(le.AppendUint32(bytes.Clone(plan[:5]), 0), ^uint32(0))
		if _, err := resolveDebugRefs(maxAdd, base); (err != nil) != (i > 0) {
			t.Fatalf("wrong overflow check for %s: %v", name, err)
		}
		base[4]++
		if _, err := resolveDebugRefs(plan, base); err == nil {
			t.Fatal("accepted another destination's base")
		}
	}
	info := make([]byte, 11)
	if err := fillDebugRefs(info, patches, true); err != nil || le.Uint32(info[2:]) != 212 || le.Uint32(info[7:]) != 0 {
		t.Fatalf("interleaved writes: %x %v", info, err)
	}
	if fillDebugRefs(make([]byte, 11), patches[:5], true) == nil {
		t.Fatal("missing destination")
	}
	patches[0], patches[1] = patches[1], patches[0]
	if fillDebugRefs(make([]byte, 11), patches, true) == nil {
		t.Fatal("accepted swapped patches")
	}
	patches[0], patches[1] = patches[1], patches[0]
	// Partially overlap the first destination's zero write across a byte boundary.
	b := le.AppendUint32(le.AppendUint32([]byte("RDP2\x03"), 5), 212)
	if err := os.WriteFile(patches[2], b, 0600); err != nil {
		t.Fatal(err)
	}
	if fillDebugRefs(make([]byte, 11), patches, true) == nil {
		t.Fatal("accepted overlap with zero write")
	}
}

func TestProjectedDWARF(t *testing.T) {
	dir := t.TempDir()
	write := func(name string, b []byte) string {
		t.Helper()
		path := filepath.Join(dir, name)
		if err := os.WriteFile(path, b, 0600); err != nil {
			t.Fatal(err)
		}
		return path
	}
	le := binary.LittleEndian
	extents := map[string]hostExtent{}
	var bases []string
	for i, name := range debugTargets {
		extents[name] = hostExtent{uint64(i * 100), 100}
	}
	for i := range projectedTargets {
		bases = append(bases, filepath.Join(dir, string(rune('a'+i))))
	}
	if err := saveDebugBases(bases, extents); err != nil {
		t.Fatal(err)
	}
	sites := []byte("RSP1")
	paths := []string{""}
	for i, j := range projectedTargets {
		base, err := os.ReadFile(bases[i])
		if err != nil {
			t.Fatal(err)
		}
		tag := byte(i + 1)
		if !bytes.Equal(base, le.AppendUint32(append([]byte("RDB3"), tag), uint32(j*100))) {
			t.Fatalf("bad base %x", base)
		}
		plan := append([]byte("RDS3"), tag)
		// The first and last partitions write interleaved, unaligned words.
		switch i {
		case 0:
			sites = le.AppendUint32(sites, 2)
			sites = le.AppendUint32(sites, 1)
			sites = le.AppendUint32(sites, 11)
			plan = le.AppendUint32(plan, 0)
			plan = le.AppendUint32(plan, 17)
		case 8:
			sites = le.AppendUint32(sites, 1)
			sites = le.AppendUint32(sites, 6)
			plan = le.AppendUint32(plan, 23)
		default:
			sites = le.AppendUint32(sites, 0)
		}
		patch, err := resolveDebugRefs(plan, base)
		if err != nil {
			t.Fatal(err)
		}
		paths = append(paths, write("patch"+string(rune('a'+i)), patch))
		if _, err := resolveDebugRefs(append(plan, 0), base); err == nil {
			t.Fatal("truncated plan accepted")
		}
		if _, err := resolveDebugRefs(le.AppendUint32(plan, ^uint32(0)), base); (err != nil) != (j > 0) {
			t.Fatal("incorrect overflow check")
		}
		base[4]++
		if _, err := resolveDebugRefs(plan, base); err == nil {
			t.Fatal("accepted mismatched tag")
		}
	}
	paths[0] = write("sites", sites)
	info := make([]byte, 16)
	if err := fillProjected(info, paths); err != nil || le.Uint32(info[6:]) != 423 || le.Uint32(info[11:]) != 17 {
		t.Fatalf("filled %x: %v", info, err)
	}
	if fillProjected(info, paths[:9]) == nil {
		t.Fatal("accepted missing partition")
	}
	if fillProjected(make([]byte, 14), paths) == nil {
		t.Fatal("accepted out of range write")
	}
	for _, bad := range [][]byte{sites[:3], sites[:len(sites)-1], append(bytes.Clone(sites), 0)} {
		paths[0] = write("sites", bad)
		if fillProjected(make([]byte, 16), paths) == nil {
			t.Fatal("accepted damaged sites")
		}
	}
	// Move the last value without rebuilding its patch.
	le.PutUint32(sites[len(sites)-4:], 5)
	paths[0] = write("sites", sites)
	info = make([]byte, 16)
	if err := fillProjected(info, paths); err != nil || le.Uint32(info[5:]) != 423 {
		t.Fatalf("moved site: %x %v", info, err)
	}
	le.PutUint32(sites[len(sites)-4:], 4)
	paths[0] = write("sites", sites)
	if fillProjected(make([]byte, 16), paths) == nil {
		t.Fatal("accepted overlap with zero write")
	}
	le.PutUint32(sites[4:], ^uint32(0))
	paths[0] = write("sites", sites)
	if fillProjected(make([]byte, 16), paths) == nil {
		t.Fatal("accepted excessive site count")
	}
}
