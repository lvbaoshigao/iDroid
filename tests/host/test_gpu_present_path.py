# SPDX-License-Identifier: GPL-3.0-or-later
"""Which way DisplayOut has the library present, and that no way holds the render thread for the GPU."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]

# What display_out.hpp takes from the NDK and the library: a reader that gives no image.
ANDROID = r'''
#pragma once
#include <cstdint>
#include <cstddef>
struct AHardwareBuffer; struct ANativeWindow; struct AImage; struct AImageReader;
struct AHardwareBuffer_Desc { uint32_t width, height, layers, format; uint64_t usage; uint32_t stride, rfu0; uint64_t rfu1; };
enum : uint64_t {
  AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN = 3, AHARDWAREBUFFER_USAGE_GPU_SAMPLED_IMAGE = 1 << 8,
  AHARDWAREBUFFER_USAGE_GPU_FRAMEBUFFER = 1 << 9, AHARDWAREBUFFER_USAGE_COMPOSER_OVERLAY = 1 << 11,
};
enum { ADATASPACE_SRGB, AIMAGE_FORMAT_RGBA_8888 };
enum media_status_t { AMEDIA_OK };
struct AImageReader_ImageListener { void* context; void (*onImageAvailable)(void*, AImageReader*); };
struct AImageReader_BufferRemovedListener { void* context; void (*onBufferRemoved)(void*, AImageReader*, AHardwareBuffer*); };
inline void AHardwareBuffer_acquire(AHardwareBuffer*) {}
inline void AHardwareBuffer_release(AHardwareBuffer*) {}
inline void AHardwareBuffer_describe(const AHardwareBuffer*, AHardwareBuffer_Desc*) {}
inline int AHardwareBuffer_sendHandleToUnixSocket(const AHardwareBuffer*, int) { return 0; }
extern "C" int AHardwareBuffer_getId(const AHardwareBuffer* b, uint64_t* id) {
  *id = reinterpret_cast<uintptr_t>(b);
  return 0;
}
inline int ANativeWindow_setBuffersDataSpace(ANativeWindow*, int) { return 0; }
inline media_status_t AImageReader_newWithUsage(int, int, int, uint64_t, int, AImageReader** r) {
  *r = reinterpret_cast<AImageReader*>(8); return AMEDIA_OK;
}
inline media_status_t AImageReader_getWindow(AImageReader*, ANativeWindow** w) {
  *w = reinterpret_cast<ANativeWindow*>(8); return AMEDIA_OK;
}
inline media_status_t AImageReader_setImageListener(AImageReader*, AImageReader_ImageListener*) { return AMEDIA_OK; }
inline media_status_t AImageReader_setBufferRemovedListener(AImageReader*, AImageReader_BufferRemovedListener*) { return AMEDIA_OK; }
inline media_status_t AImageReader_acquireNextImageAsync(AImageReader*, AImage** i, int*) { *i = nullptr; return AMEDIA_OK; }
inline void AImageReader_delete(AImageReader*) {}
inline void AImage_deleteAsync(AImage*, int) {}
inline media_status_t AImage_getTimestamp(const AImage*, int64_t*) { return AMEDIA_OK; }
inline media_status_t AImage_getHardwareBuffer(const AImage*, AHardwareBuffer**) { return AMEDIA_OK; }
typedef void (*RvgAndroidAhbReleaseFn)(void*, int32_t, bool);
struct RvgAndroidAhbSink {
  uint32_t struct_size; void* ctx; uint32_t width, height; uint64_t usage; uint32_t max_images;
  void (*present)(void*, const void*, void*, int32_t, int64_t, RvgAndroidAhbReleaseFn, void*);
  void (*retire_ring)(void*, const void*);
};
inline bool rvg_android_replace_native_window(void*) { return false; }
'''
HEADERS = ('android/data_space.h', 'android/hardware_buffer.h', 'android/native_window.h',
           'media/NdkImageReader.h', 'reims_vgpu.h')

# Prints "reader", "ring" (its present came back before the frame's fence) or "ring held".
# With arg "fifo": binds a mock direct display link in the parent process, verifies PanVK AHB
# present returns before fences signal, nothing reaches the socket before fence 1 signals, and
# both frames arrive in FIFO order without kDisplayAcquireFence after their fences signal.
MAIN = r'''
#include "display_out.hpp"
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <sys/un.h>
static void say(const char*, ...) {}
static void released(void*, int32_t fence, bool) { if (fence >= 0) close(fence); }

static int run_fifo_test() {
  int srv = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
  if (srv < 0) return 2;
  sockaddr_un sa = {};
  sa.sun_family = AF_UNIX;
  char name[64];
  const size_t n = idroid_display_socket_name(name, sizeof name, true);
  if (n == 0) return 2;
  memcpy(sa.sun_path + 1, name, n);
  const socklen_t len = offsetof(sockaddr_un, sun_path) + 1 + n;
  if (bind(srv, reinterpret_cast<sockaddr*>(&sa), len) != 0 || listen(srv, 4) != 0) return 2;

  int sync_p[2], ack_p[2];
  if (pipe(sync_p) != 0 || pipe(ack_p) != 0) return 2;

  pid_t child = fork();
  if (child < 0) return 2;
  if (child == 0) {
    close(srv);
    close(sync_p[0]);
    close(ack_p[1]);
    setenv("IDROID_DISPLAY_DIRECT", "1", 1);
    setenv(IDROID_COMPANION_DISPLAY_ENV, "1", 1);
    auto* out = new DisplayOut(say);
    if (!out->start(64, 64, "/libidroidrelay.so")) _exit(2);
    for (int i = 0; i < 200 && !out->showing(); ++i)
      std::this_thread::sleep_for(std::chrono::milliseconds(10));
    if (!out->showing()) _exit(3);
    const RvgAndroidAhbSink sink = out->ahb_sink();
    if (!sink.present) _exit(4);
    int f1[2], f2[2];
    if (pipe(f1) != 0 || pipe(f2) != 0) _exit(2);
    auto t0 = std::chrono::steady_clock::now();
    sink.present(sink.ctx, &f1, reinterpret_cast<void*>(0x101), f1[0], 1, released, nullptr);
    sink.present(sink.ctx, &f1, reinterpret_cast<void*>(0x202), f2[0], 2, released, nullptr);
    auto dt_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                     std::chrono::steady_clock::now() - t0).count();
    char ok = dt_ms < 100 ? '1' : '0';
    // Signal frame 2 before frame 1 to prove strict FIFO ordering.
    (void)!write(f2[1], "", 1);
    std::this_thread::sleep_for(std::chrono::milliseconds(80));
    (void)!write(sync_p[1], &ok, 1);
    // Wait until parent completes its pre-signal poll before signaling fence 1.
    char go = 0;
    if (read(ack_p[0], &go, 1) != 1) _exit(5);
    close(ack_p[0]);
    (void)!write(f1[1], "", 1);
    std::this_thread::sleep_for(std::chrono::milliseconds(150));
    close(f1[1]); close(f2[1]); close(sync_p[1]);
    _exit(0);
  }
  close(sync_p[1]);
  close(ack_p[0]);
  int conn = accept(srv, nullptr, nullptr);
  if (conn < 0) return 2;
  DisplayPacket show = {kDisplayShowing, 1, 0, kDisplayVersion, 0};
  if (send(conn, &show, sizeof show, 0) != static_cast<ssize_t>(sizeof show)) return 2;

  char dt_ok = '0';
  if (read(sync_p[0], &dt_ok, 1) != 1) return 2;
  close(sync_p[0]);
  // Check non-blocking: zero packets should be readable before frame 1's fence signals.
  pollfd pfd = {conn, POLLIN, 0};
  int before = poll(&pfd, 1, 0);
  printf("dt_ok=%c before=%d\n", dt_ok, before);
  (void)!write(ack_p[1], "1", 1);
  close(ack_p[1]);

  int got_frames = 0;
  while (got_frames < 2) {
    pollfd w = {conn, POLLIN, 0};
    if (poll(&w, 1, 2000) <= 0) break;
    DisplayPacket p = {};
    ssize_t r = recv(conn, &p, sizeof p, 0);
    if (r <= 0) break;
    if (p.magic == kDisplayFrame) {
      printf("frame buf=%#x seq=%u acq=%u\n", p.a, p.c, (p.d & kDisplayAcquireFence) ? 1u : 0u);
      ++got_frames;
    }
  }
  fflush(stdout);
  close(conn);
  close(srv);
  int st = 0;
  waitpid(child, &st, 0);
  return WIFEXITED(st) && WEXITSTATUS(st) == 0 ? 0 : 1;
}

static bool cache_read(int descriptor, void* output, size_t size) {
  auto* bytes = static_cast<unsigned char*>(output);
  while (size) {
    pollfd waiting = {descriptor, POLLIN, 0};
    int ready;
    do ready = poll(&waiting, 1, 3000); while (ready < 0 && errno == EINTR);
    if (ready <= 0) return false;
    ssize_t received = read(descriptor, bytes, size);
    if (received < 0 && errno == EINTR) continue;
    if (received <= 0) return false;
    bytes += received;
    size -= static_cast<size_t>(received);
  }
  return true;
}

static bool cache_command(int descriptor, uint64_t command) {
  ssize_t sent;
  do sent = write(descriptor, &command, sizeof command); while (sent < 0 && errno == EINTR);
  return sent == static_cast<ssize_t>(sizeof command);
}

static void cache_released(void* context, int32_t fence, bool) {
  if (fence >= 0) close(fence);
  ++*static_cast<std::atomic<unsigned>*>(context);
}

static bool cache_receive(int connection, std::array<uint64_t, kDisplayBufferCacheSize>& cached,
                          uint64_t expected, unsigned expected_handles) {
  unsigned handles = 0;
  for (;;) {
    pollfd waiting = {connection, POLLIN, 0};
    if (poll(&waiting, 1, 3000) <= 0) return false;
    DisplayPacket packet = {};
    if (recv(connection, &packet, sizeof packet, 0) != static_cast<ssize_t>(sizeof packet)) return false;
    const uint64_t buffer_id = static_cast<uint64_t>(packet.b) << 32 | packet.a;
    if (packet.magic == kDisplayBuffer) {
      if (!buffer_id) return false;
      auto slot = std::find(cached.begin(), cached.end(), buffer_id);
      if (slot == cached.end()) slot = std::find(cached.begin(), cached.end(), uint64_t{0});
      if (slot == cached.end()) slot = cached.begin() + buffer_id % cached.size();
      *slot = buffer_id;
      ++handles;
    } else if (packet.magic == kDisplayFrame) {
      if (buffer_id != expected || handles != expected_handles) return false;
      if (!buffer_id) return true;
      if (std::find(cached.begin(), cached.end(), buffer_id) == cached.end()) return false;
      DisplayPacket release = {kDisplayReleased, packet.c, 0, 0, 0};
      return send(connection, &release, sizeof release, MSG_NOSIGNAL) == static_cast<ssize_t>(sizeof release);
    } else {
      return false;
    }
  }
}

static int run_cache_test() {
  const uint64_t retire_command = UINT64_MAX, hide_command = UINT64_MAX - 1, reconnect_command = UINT64_MAX - 2;
  int server = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
  if (server < 0) return 2;
  sockaddr_un address = {};
  address.sun_family = AF_UNIX;
  char name[64];
  const size_t name_size = idroid_display_socket_name(name, sizeof name, true);
  if (!name_size) return 2;
  memcpy(address.sun_path + 1, name, name_size);
  if (bind(server, reinterpret_cast<sockaddr*>(&address), offsetof(sockaddr_un, sun_path) + 1 + name_size) != 0 ||
      listen(server, 4) != 0) return 2;
  int commands[2], replies[2];
  if (pipe(commands) != 0 || pipe(replies) != 0) return 2;
  pid_t child = fork();
  if (child < 0) return 2;
  if (child == 0) {
    close(server);
    close(commands[1]);
    close(replies[0]);
    setenv("IDROID_DISPLAY_DIRECT", "1", 1);
    setenv(IDROID_COMPANION_DISPLAY_ENV, "1", 1);
    auto* output = new DisplayOut(say);
    if (!output->start(64, 64, "/libidroidrelay.so")) _exit(2);
    for (unsigned attempt = 0; attempt < 400 && !output->showing(); ++attempt)
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
    if (!output->showing()) _exit(3);
    const RvgAndroidAhbSink sink = output->ahb_sink();
    if (!sink.present || !sink.retire_ring) _exit(4);
    std::atomic<unsigned> releases{0};
    unsigned frames = 0, ring = 0;
    for (;;) {
      uint64_t command = 0;
      if (!cache_read(commands[0], &command, sizeof command)) _exit(5);
      if (!command) _exit(0);
      if (command == retire_command) {
        sink.retire_ring(sink.ctx, reinterpret_cast<void*>(static_cast<uintptr_t>(++ring)));
      } else if (command == hide_command) {
        output->hide();
      } else if (command == reconnect_command) {
        for (unsigned attempt = 0; attempt < 400 && output->showing(); ++attempt)
          std::this_thread::sleep_for(std::chrono::milliseconds(5));
        if (output->showing()) _exit(6);
        if (write(replies[1], "0", 1) != 1) _exit(9);
        for (unsigned attempt = 0; attempt < 400 && !output->showing(); ++attempt)
          std::this_thread::sleep_for(std::chrono::milliseconds(5));
        if (!output->showing()) _exit(7);
      } else {
        output->note_presented(0);
        sink.present(sink.ctx, reinterpret_cast<void*>(static_cast<uintptr_t>(ring + 1)),
                     reinterpret_cast<void*>(static_cast<uintptr_t>(command)), -1, 0, cache_released, &releases);
        ++frames;
        for (unsigned attempt = 0; attempt < 400 && releases.load() < frames; ++attempt)
          std::this_thread::sleep_for(std::chrono::milliseconds(5));
        if (releases.load() != frames) _exit(8);
      }
      if (write(replies[1], "1", 1) != 1) _exit(9);
    }
  }
  close(commands[0]);
  close(replies[1]);
  auto connect_peer = [&] {
    pollfd waiting = {server, POLLIN, 0};
    if (poll(&waiting, 1, 3000) <= 0) return -1;
    int peer = accept(server, nullptr, nullptr);
    DisplayPacket showing = {kDisplayShowing, 1, 0, kDisplayVersion, 0};
    if (peer >= 0 && send(peer, &showing, sizeof showing, MSG_NOSIGNAL) == static_cast<ssize_t>(sizeof showing))
      return peer;
    if (peer >= 0) close(peer);
    return -1;
  };
  auto replied = [&](char expected = '1') {
    char reply = 0;
    return cache_read(replies[0], &reply, sizeof reply) && reply == expected;
  };
  int connection = connect_peer();
  std::array<uint64_t, kDisplayBufferCacheSize> cached{};
  unsigned frames = 0, handles = 0;
  auto present = [&](uint64_t buffer_id) {
    const unsigned missing = std::find(cached.begin(), cached.end(), buffer_id) == cached.end();
    if (!cache_command(commands[1], buffer_id) || !cache_receive(connection, cached, buffer_id, missing) || !replied())
      return false;
    ++frames;
    handles += missing;
    return true;
  };
  const uint64_t high = 1ULL << 40;
  bool okay = connection >= 0;
  for (uint64_t index = 1; okay && index <= 16; ++index) okay = present(high + index);
  if (okay) okay = present(high + 16) && present(high + 16);
  if (okay) okay = cache_command(commands[1], retire_command) && replied() && present(high + 16);
  if (okay) okay = cache_command(commands[1], hide_command) && cache_receive(connection, cached, 0, 0) && replied() &&
                   present(high + 16);
  if (okay) okay = present(high + 33) && present(high + 33) && present(high + 2) && present(high + 2) &&
                   present((2ULL << 40) + 2) && present(high + 2);
  for (uint64_t index = 34; okay && index <= 40; ++index) okay = present(high + index);
  uint64_t entropy = 0x4d435f4341434845ULL;
  for (unsigned index = 0; okay && index < 96; ++index) {
    entropy = entropy * 6364136223846793005ULL + 1442695040888963407ULL;
    const uint64_t buffer_id = ((((entropy >> 16) & 7) + 1) << 40) | (((entropy >> 32) & 63) + 1);
    okay = present(buffer_id);
  }
  if (okay) {
    okay = cache_command(commands[1], reconnect_command);
    close(connection);
    connection = -1;
    okay = okay && replied('0');
    if (okay) connection = connect_peer();
    cached.fill(0);
    okay = okay && connection >= 0 && replied() && present(high + 40) && present(high + 40);
  }
  if (okay) okay = cache_command(commands[1], 0);
  else kill(child, SIGKILL);
  close(commands[1]);
  close(replies[0]);
  if (connection >= 0) close(connection);
  close(server);
  int status = 0;
  waitpid(child, &status, 0);
  okay = okay && WIFEXITED(status) && WEXITSTATUS(status) == 0;
  if (okay) printf("cache frames=%u handles=%u reconnect=1\n", frames, handles);
  fflush(stdout);
  return okay ? 0 : 1;
}

int main(int argc, char** argv) {
  signal(SIGPIPE, SIG_IGN);
  if (argc >= 2 && strcmp(argv[1], "fifo") == 0) _exit(run_fifo_test());
  if (argc >= 2 && strcmp(argv[1], "cache") == 0) _exit(run_cache_test());
  if (argc >= 2 && strcmp(argv[1], "ram") == 0) {
    printf("%d %d %d %d %d %d\n",
           DisplayOut::ring_images_for_ram(0),
           DisplayOut::ring_images_for_ram(4ULL << 30),
           DisplayOut::ring_images_for_ram(5585744ULL * 1024ULL),
           DisplayOut::ring_images_for_ram(DisplayOut::kLowRamBytes),
           DisplayOut::ring_images_for_ram(DisplayOut::kLowRamBytes + 4096ULL),
           DisplayOut::ring_images_for_ram(8ULL << 30));
    fflush(stdout);
    _exit(0);
  }
  auto* out = new DisplayOut(say);
  if (!out->start(64, 64, "exit 1 #")) return 2;
  const RvgAndroidAhbSink sink = out->ahb_sink();
  if (!sink.present) { puts("reader"); fflush(stdout); _exit(0); }
  int fence[2];
  if (pipe(fence) != 0) return 2;
  std::atomic<bool> signalled{false};
  std::thread gpu([&] {
    std::this_thread::sleep_for(std::chrono::milliseconds(300));
    signalled = true;
    (void)!write(fence[1], "", 1);  // the reading end may be closed by now
  });
  sink.present(sink.ctx, &fence, reinterpret_cast<void*>(8), fence[0], 1, released, nullptr);
  puts(signalled ? "ring held" : "ring");
  fflush(stdout);
  gpu.join();
  _exit(0);
}
'''


class PresentCacheSourceContract(unittest.TestCase):
    def test_sender_and_receiver_share_the_bounded_cache_policy(self):
        protocol = (ROOT / 'kernel/display_link.h').read_text()
        sender = (ROOT / 'gpu/host/display_out.hpp').read_text()
        receiver = (ROOT / 'app/jni/display.c').read_text()
        self.assertIn('kDisplayBufferCacheSize = 16', protocol)
        self.assertIn('display_buffer_cache_slot(', protocol)
        self.assertIn('std::array<uint64_t, kDisplayBufferCacheSize> sent_{}', sender)
        self.assertIn('display_buffer_cache_slot(sent_.data(), id)', sender)
        self.assertIn('if (sent_[slot] != id)', sender)
        self.assertIn('if (ok) sent_[slot] = id;', sender)
        self.assertIn('kBuffers = kDisplayBufferCacheSize', receiver)
        self.assertIn('g_buffers[index].buffer ? g_buffers[index].id : 0', receiver)
        self.assertIn('display_buffer_cache_slot(ids, id)', receiver)
        sending = sender[sender.index('bool send_frame_locked('):sender.index('void record_sent_frame_locked(')]
        self.assertLess(sending.index('AHardwareBuffer_sendHandleToUnixSocket'), sending.index('sent_[slot] = id'))

    def test_only_disconnect_clears_the_senders_cache(self):
        sender = (ROOT / 'gpu/host/display_out.hpp').read_text()
        self.assertEqual(sender.count('sent_.fill(0)'), 1)
        self.assertIn('frame_swaps_.clear();', sender)
        self.assertNotIn('sent_.erase(', sender)
        self.assertNotIn('sent_.insert(', sender)
        self.assertNotIn('sent_.clear(', sender)
        retirement = sender[sender.index('std::vector<AHardwareBuffer*> take_fallback_buffers_locked('):
                            sender.index('struct HeldAhb {')]
        self.assertNotRegex(retirement, r'\bsent_\b')
        ring_retirement = sender[sender.index('void retire_ahb_ring('):sender.index('bool poll_panvk_fence_locked(')]
        self.assertNotRegex(ring_retirement, r'\bsent_\b')
        hidden = sender[sender.index('void hide() {'):sender.index('\n private:', sender.index('void hide() {'))]
        self.assertNotRegex(hidden, r'\bsent_\b')


@unittest.skipUnless(sys.platform.startswith('linux'), 'gpu-host is a Linux program')
class PresentPath(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        base = Path(cls.dir.name)
        for name in HEADERS:
            (base / name).parent.mkdir(exist_ok=True)
            (base / name).write_text('#pragma once\n#include "ndk.h"\n')
        (base / 'ndk.h').write_text(ANDROID)
        (base / 'main.cpp').write_text('#include <csignal>\n' + MAIN)
        cls.program = base / 'present-path'
        subprocess.run([os.environ.get('CXX', 'c++'), '-std=c++17', '-O1', '-pthread', '-rdynamic', '-I', base,
                        '-I', ROOT / 'gpu/host', '-I', ROOT / 'kernel', base / 'main.cpp', '-o', cls.program,
                        '-ldl'], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def way(self, driver=None, asked=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith('IDROID_')}
        if driver:
            env['IDROID_VULKAN_DRIVER_NAME'] = driver
        if asked is not None:
            env['IDROID_PRESENT_RING'] = asked
        return subprocess.run([self.program], env=env, check=True, timeout=20, stdout=subprocess.PIPE,
                              text=True).stdout.strip()

    def test_panvk_presents_ring_asynchronously(self):
        self.assertEqual(self.way('libvulkan_panfrost.so'), 'ring')
        self.assertEqual(self.way('libvulkan_panfrost.so', '1'), 'ring')

    def test_panvk_ring_polls_fences_in_fifo_order(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith('IDROID_')}
        env['IDROID_VULKAN_DRIVER_NAME'] = 'libvulkan_panfrost.so'
        out = subprocess.run([self.program, 'fifo'], env=env, check=True, timeout=20,
                             stdout=subprocess.PIPE, text=True).stdout.strip().splitlines()
        self.assertEqual(out, [
            'dt_ok=1 before=0',
            'frame buf=0x101 seq=1 acq=0',
            'frame buf=0x202 seq=2 acq=0',
        ])

    def test_other_drivers_present_the_ring(self):
        self.assertEqual(self.way(), 'ring')
        self.assertEqual(self.way('libvulkan_freedreno.so'), 'ring')

    def test_display_buffer_cache_tracks_eviction_and_reconnect(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith('IDROID_')}
        env['IDROID_PRESENT_RING'] = '1'
        output = subprocess.run([self.program, 'cache'], env=env, check=True, timeout=20,
                                stdout=subprocess.PIPE, text=True).stdout.strip()
        self.assertEqual(output, 'cache frames=131 handles=124 reconnect=1')

    def test_either_way_can_be_asked_for(self):
        self.assertEqual(self.way(asked='0'), 'reader')
        self.assertEqual(self.way('libvulkan_panfrost.so', '0'), 'reader')
        self.assertEqual(self.way('libvulkan_panfrost.so', ''), 'ring')

    def test_ring_images_scales_with_ram(self):
        out = subprocess.run([self.program, 'ram'], check=True, timeout=20,
                             stdout=subprocess.PIPE, text=True).stdout.strip()
        self.assertEqual(out, '8 4 4 4 8 8')


if __name__ == '__main__':
    unittest.main()
