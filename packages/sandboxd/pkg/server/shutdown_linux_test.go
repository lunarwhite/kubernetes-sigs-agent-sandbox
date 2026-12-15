// Copyright 2026 The Kubernetes Authors.
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

//go:build linux

package server

import (
	"context"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"

	"github.com/go-logr/logr"
	"github.com/stretchr/testify/require"

	processv1 "sigs.k8s.io/agent-sandbox/packages/sandboxd/spec/process/v1"
)

// setSubreaper sets whether the test process inherits orphaned descendants, as
// sandboxd does when it runs as PID 1.
func setSubreaper(t *testing.T, on bool) {
	t.Helper()
	const prSetChildSubreaper = 36
	var arg uintptr
	if on {
		arg = 1
	}
	_, _, errno := syscall.RawSyscall(syscall.SYS_PRCTL, prSetChildSubreaper, arg, 0)
	require.Zero(t, errno)
}

// TestShutdownProcessesWaitsForGroupMembers verifies that shutdown keeps
// waiting while a process in a child's group runs its SIGTERM handler, even
// after the child itself has exited and the member holds none of its output
// pipes.
func TestShutdownProcessesWaitsForGroupMembers(t *testing.T) {
	skipIfGVisor(t)
	// Adopt orphans as sandboxd does as PID 1, so the result doesn't depend on
	// whether the host's init reaps the member's zombie promptly.
	setSubreaper(t, true)
	t.Cleanup(func() { setSubreaper(t, false) })
	root := t.TempDir()
	srv, err := New(Options{RootDir: root, Log: logr.Discard()})
	require.NoError(t, err)
	reaperCtx, stopReaper := context.WithCancel(context.Background())
	reaperDone := make(chan struct{})
	go func() {
		defer close(reaperDone)
		srv.RunReaper(reaperCtx)
	}()
	t.Cleanup(func() {
		stopReaper()
		<-reaperDone
	})
	client := newAuthGRPCClient(t, srv)

	member := `sh -c 'trap "sleep 1; touch cleaned; exit 0" TERM; touch started; while :; do sleep 0.05; done'`
	done := make(chan struct{})
	go func() {
		defer close(done)
		_, _ = client.Execute(testCtx(t), &processv1.ExecuteRequest{
			Config: &processv1.ProcessConfig{Command: []string{"sh", "-c", member + " >/dev/null 2>&1 & wait"}},
		})
	}()
	require.Eventually(t, func() bool {
		_, err := os.Stat(filepath.Join(root, "started"))
		return err == nil
	}, 10*time.Second, 20*time.Millisecond)

	start := time.Now()
	srv.ShutdownProcesses(context.Background())
	require.Less(t, time.Since(start), processShutdownGrace)
	require.FileExists(t, filepath.Join(root, "cleaned"))
	<-done
}
