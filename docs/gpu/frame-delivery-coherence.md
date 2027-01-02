# Display handle caches and failed surface downloads

These two source defects were found while investigating Minecraft hitches, old-view
reappearance and black frames. Neither defect has been tied to an affected frame in a
device trace. Fixing these paths does not establish a repair of water optics or game FPS.

## The sender must mirror the receiver's handle cache

The Android display receiver caches 16 AHardwareBuffer handles. The original GPU host
remembered every ID it had sent on the connection, even after a later handle displaced
that ID from the receiver. Fewer than 16 simultaneously live images does not prevent this:
old rings leave historical handles in the receiver, and opaque platform IDs need not be
consecutive.

For example, sending IDs 1 through 16 fills the receiver. Sending ID 17 replaces the slot
holding ID 2. The original host then sent a frame naming ID 2 without its handle because
that ID remained in its set. The receiver could not apply the frame and released it
without displaying it. Modulo collisions between live IDs can repeat this loss.

Both ends now use the existing receiver replacement policy through
`display_buffer_cache_slot`: retain an existing ID's slot, otherwise use the first empty
slot, otherwise use `id % 16`. The host mirrors those 16 slots and sends a displaced
handle again before its next frame. A normal cache hit still sends no handle. The mirror
advances only after both the header and handle send succeed, and disconnect clears it.

Producer buffer removal and ring retirement do not empty mirror slots: the receiver still
owns those cached handles. Emptying a slot on only one side would change the next insertion
position and break the mirror again. This needs no new packet, capability bit or version.
Acquire fences, release callbacks and frame ordering are unchanged. A repeated ID retains
the receiver's original handle, preserving the existing SurfaceFlinger cache workaround.

## A refused download must not clear dirty state

An IOSurface CPU lock can require a GPU-to-CPU download. A successful control-ring
transport does not mean the device completed that download: its reply can be non-OK.
The original host only logged that refusal, then ran successful synchronization cleanup.
It cleared the captured write records, left the surface marked unwritten, and advanced
the CPU generation for a write lock. A later CPU lock could therefore skip the download
and keep reading old pages.

A non-OK download now returns `kIOReturnUnsupported` through the existing failure path.
The surface remains dirty, captured write records are not consumed by successful-download
cleanup, and its CPU generation does not advance. A subsequent lock retries. Successful
attachment remains attached even if the following download fails. Refusal accounting runs
under the surface mutex so downloads of different surfaces cannot race the counter.

The kernel's current `gpu::surface_lock` wrapper ignores the host result. This fix prevents
permanently losing the retry and falsely claiming coherent pages; it does not guarantee
that the first failed CPU read cannot observe stale pixels.

## Validation boundaries

Pure Python source-contract checks can run without a compiler. Native regression fixtures
exercise the production display sender with a mock receiver and the production surface-lock
method with refused downloads, retries and concurrent refusals. Those fixtures compile C++
and must run in Actions when local builds are prohibited. Mock regressions do not measure
physical presentation, Minecraft frame time, or water/depth pixels.
