# Escaped buffer ranges and retiring surface textures

These paths were investigated while diagnosing Minecraft rendering and movement stalls on
Mali-G720-Immortalis MC12 with ARM's r44p1 driver. The fixes address resource accounting and
surface lifetime; their tests do not establish the cause of every visible rendering defect.

## Non-coherent Shared memory

A buffer address can escape its argument binding through another buffer. When the recorded
commands can follow such addresses, reims-vgpu declares the escaped resources to
metal2vulkan before submission. Declaring the parent Shared allocation for every small buffer
makes cache maintenance cover unrelated bytes. An authored 256-byte-buffer regression on
this device flushed 65,536 bytes with whole-block declarations and 256 with buffer-range
declarations. This is a byte-count result, not a measured Minecraft frame-rate improvement.

Each escaped buffer retains a stable payload containing its runtime buffer and parent import.
`CommandBuffer::declare_buffer` keeps that buffer until retirement, flushes its own range
before submission and, for possible writes, records completion flush and invalidate. It does
not construct an encoder or enumerate overlapping aliases. A declared whole heap still
covers its whole block; buffer declarations inside it need not be repeated. Ranges are
widened to the non-coherent atom size and merged before cache maintenance.

Two CPU-side structures matter when many buffers escape:

- The escape registry indexes Arc data addresses while retaining its vector's snapshot
  order and reference counts. Registration and removal have expected amortized constant
  lookup cost rather than scanning every registered payload.
- Write ranges compact in batches. The next threshold is at least 64 and twice the previous
  compacted union's size. Triggering solely at a power-of-two vector length can repeatedly
  sort the same ranges when compaction removes only one duplicate. In the deterministic
  regression, 512 alternating additions compact 9 times instead of 511.

The regressions cover separated buffers, aliases, writes through escaped addresses and
whole-heap compatibility. They must retain real GPU work: an empty command buffer can skip
submission and therefore legitimately perform no submission-time cache maintenance.

## Heap declarations across pass cuts

A render pass can continue in another runtime command buffer. The new piece keeps the old
piece's blocks, fences and parameter-ring storage, but computes address-based reads and
writes from its own commands. A block kept only by `use_heap` must retain that classification
when carried: treating its retention as a direct use introduces whole-block flush and
invalidate even when the new piece reaches no memory through addresses.

`Building::carry` preserves the source recording's declaration-only marker. A direct use in
either recording still takes precedence, actual buffer and texture writes keep their own
ranges, and the existing driver workaround that requires whole-block Shared heap coherence
remains in force. This does not narrow a heap's range or the scope of shared-event settling.

The runtime regressions cover zero, one and three cuts with real Private or Shared fills.
Unused heap declarations must add no cache-maintenance calls; a Shared fill still flushes
and settles its own atom-aligned bytes. A separate classification matrix covers direct uses
before and after the declaration, a direct use in the destination recording, both memory
classes, and the device's ordinary and non-coherent-view modes. These tests require a runtime
device; syntax and patch-replay checks alone do not establish frame-rate or pixel correctness.

## Surface retirement

A texture's live table entry can disappear before its IOSurface name is removed. Selecting
only the newest name can then refuse a present even while an older texture of the surface
is live. Present and CPU-generation lookup search names newest first and select the first
live texture. Cache filling uses that present's held span without repeating the lookup.
The surface-name, context and table locks protect selection;
GPU waits and destruction run outside them. Once every texture is retired, lookup still
fails rather than reviving a dead entry.

The deterministic regression leaves retired names in place and checks selection of older
live textures. A two-cache regression also checks that filling the held present still targets
its original cache after a new lookup selects the other texture. These checks target the
lookup race, not its frequency in a running game.

## Separating rendering faults

Water transparency and lighting require the actual depth producers, sampled resources and
draw states to agree. Cache byte counts alone cannot establish that. `--trace-pipelines`
records attachment formats, blend equations and depth/stencil state definitions;
`--trace-draws` connects their IDs to the pass attachments and sampled texture slots.
Capture both from the same run. These verbose diagnostics can produce large logs and
distort timing, so do not use them for before/after frame-rate comparisons.
