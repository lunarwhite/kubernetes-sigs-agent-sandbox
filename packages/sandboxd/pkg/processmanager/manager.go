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

package processmanager

import (
	"errors"
	"sync"
	"sync/atomic"
	"syscall"
)

// ProcessRegistry provides thread-safe management of virtual process IDs
// and process handles.
type ProcessRegistry struct {
	mu         sync.RWMutex
	processes  map[int32]*ManagedProcess
	pidCounter atomic.Int32

	// childMu guards shuttingDown and children, which counts the OS PIDs
	// that StartChild started and WaitChild has not yet collected.
	childMu      sync.Mutex
	children     map[int]int
	shuttingDown bool
}

// ErrShuttingDown is returned by StartChild once BeginShutdown has been called.
var ErrShuttingDown = errors.New("sandboxd is shutting down")

// NewProcessRegistry returns an empty registry.
func NewProcessRegistry() *ProcessRegistry {
	return &ProcessRegistry{
		processes: make(map[int32]*ManagedProcess),
		children:  make(map[int]int),
	}
}

// NextPID generates a monotonically incrementing virtual process ID starting
// at 1. Wrap-around after 2^31 starts is acceptable: IDs only need to be
// unique among concurrently live processes in the registry.
func (r *ProcessRegistry) NextPID() int32 {
	return r.pidCounter.Add(1)
}

// Register adds p to the registry, keyed by its virtual ID.
func (r *ProcessRegistry) Register(p *ManagedProcess) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.processes[p.ID] = p
}

// Get looks up a process by virtual ID.
func (r *ProcessRegistry) Get(pid int32) (*ManagedProcess, bool) {
	r.mu.RLock()
	defer r.mu.RUnlock()
	p, ok := r.processes[pid]
	return p, ok
}

// Remove deletes a process from the registry.
func (r *ProcessRegistry) Remove(pid int32) {
	r.mu.Lock()
	defer r.mu.Unlock()
	delete(r.processes, pid)
}

// BeginShutdown makes every later StartChild fail with ErrShuttingDown.
func (r *ProcessRegistry) BeginShutdown() {
	r.childMu.Lock()
	defer r.childMu.Unlock()
	r.shuttingDown = true
}

// SignalAll sends sig to the process group of every child recorded by
// StartChild, which covers both Start processes and Execute commands, and
// returns the IDs of the groups it signalled. If the group signal fails, it
// signals the child's PID instead.
func (r *ProcessRegistry) SignalAll(sig syscall.Signal) []int {
	r.childMu.Lock()
	defer r.childMu.Unlock()
	var groups []int
	for pid := range r.children {
		if err := syscall.Kill(-pid, sig); err != nil {
			_ = syscall.Kill(pid, sig)
		} else {
			groups = append(groups, pid)
		}
	}
	return groups
}

// Running reports whether a child recorded by StartChild is still uncollected
// or any process group in groups still has a member. A zombie counts as a
// member until its parent reaps it.
func (r *ProcessRegistry) Running(groups []int) bool {
	r.childMu.Lock()
	children := len(r.children)
	r.childMu.Unlock()
	if children > 0 {
		return true
	}
	for _, pgid := range groups {
		// EPERM still means the group has a member.
		if err := syscall.Kill(-pgid, 0); !errors.Is(err, syscall.ESRCH) {
			return true
		}
	}
	return false
}
