// Copyright 2026 The Bazel Authors. All rights reserved.
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//    http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

package main

import (
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// Exercise the actual plan builder with nonexistent archive paths. Reading
// any of the object bytes here would destroy body-edit reuse.
func TestLinkPlan(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("Linux-only experiment")
	}
	t.Setenv("GOROOT", "root")
	dir := t.TempDir()
	write := func(name, contents string) string {
		path := filepath.Join(dir, name)
		if err := os.WriteFile(path, []byte(contents), 0600); err != nil {
			t.Fatal(err)
		}
		return path
	}
	read := func(path string) string {
		b, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		return string(b)
	}
	mainImports := write("main", "a\n")
	a := write("a", "b\n")
	b := write("b", "")
	c := write("c", "")
	plan := filepath.Join(dir, "plan")
	skipped := filepath.Join(dir, "skipped")
	args := []string{
		"-sdk", "root", "-installsuffix", "linux_amd64",
		"-main_imports", mainImports, "-main_package_path", "a",
		"-imports", "a=" + a, "-imports", "b=" + b, "-imports", "c=" + c,
		"-package_list", write("stdlib", "runtime\n"),
		"-arc", "pkg=a=a.a", "-arc", "pkg=b=b.a", "-arc", "pkg=c=c.a",
		"-arc", "alias=alias=b.a", "-arc", "native=other=other.a",
		"-link_input", "other.a", "-plan_out", plan, "-skipped_archives", skipped,
	}
	if err := link(args); err != nil {
		t.Fatal(err)
	}
	cfg := read(plan)
	for _, want := range []string{"packagefile runtime=root/pkg/linux_amd64/runtime.a\n", "packagefile a=a.a\n", "packagefile b=b.a\n", "modinfo "} {
		if !strings.Contains(cfg, want) {
			t.Fatalf("missing %q in %s", want, cfg)
		}
	}
	if strings.Contains(cfg, "packagefile c=") || read(skipped) != "c.a\n" {
		t.Fatalf("plan %s, skipped %q", cfg, read(skipped))
	}
	// Activating a formerly unused dependency must restore the archive.
	write("a", "b\nc\n")
	if err := link(args); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(read(plan), "packagefile c=c.a\n") || read(skipped) != "" {
		t.Fatal("missing newly imported package")
	}
	if err := link(append(args, "-arc", "duplicate=alias=dup.a")); err == nil || !strings.Contains(err.Error(), "package conflict") {
		t.Fatalf("unused duplicate must still fail, got %v", err)
	}
}

func TestUnusedGraphs(t *testing.T) {
	manifest := []byte("d/unread.a.symgraph\nd/retained.a.symgraph\n")
	skipped := []byte("d/unread.a\nd/no-graph.a\n")
	if got, want := string(unusedGraphs(skipped, manifest)), string(skipped)+"d/unread.a.symgraph\n"; got != want {
		t.Fatalf("got %q, want %q", got, want)
	}
	if got := unusedGraphs(nil, manifest); len(got) != 0 {
		t.Fatalf("unexpected unused inputs %q", got)
	}
}
