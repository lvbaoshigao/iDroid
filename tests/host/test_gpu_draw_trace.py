# SPDX-License-Identifier: GPL-3.0-or-later

from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SOURCE = (ROOT / "gpu/host/gpu-host.cpp").read_text(encoding="utf-8")


class DrawTraceSourceContract(unittest.TestCase):
    def test_window_is_explicit_and_excludes_unbounded_trace(self):
        self.assertIn('!strcmp(argv[arg], "--trace-draws-window")', SOURCE)
        self.assertIn("g_draw_trace_window.enabled() && (g_trace || g_trace_pipelines)", SOURCE)
        self.assertIn("if (g_trace || g_draw_trace_window.wants(c.name)) scan_posted<true>", SOURCE)

    def test_selection_precedes_snapshot_and_has_no_uniform_read(self):
        scan = SOURCE[SOURCE.index("void scan_posted("):SOURCE.index("// A completion's delivery:")]
        self.assertLess(scan.index("g_draw_trace_window.select(c.name"), scan.index("record.resize(length)"))
        self.assertIn("if (trace_buffer) {\n          record.resize(length);", scan)
        self.assertIn("trace_op && !g_draw_trace_window.enabled() &&\n"
                      "                     h.tag == RGFX_OP_COMPUTE_SET_BUFFERS", scan)
        self.assertIn("!trace-text-limit", scan)
        self.assertIn("kDrawTraceTextCap = 256u << 10", scan)

    def test_depth_producer_and_compute_dimensions_are_observable(self):
        scan = SOURCE[SOURCE.index("void scan_posted("):SOURCE.index("// A completion's delivery:")]
        self.assertNotIn("& 0xffff", scan)
        for field in ("clear_depth_bits", "depth_resolve_filter", "clear_stencil",
                      "store_action_options", "resolve_texture_obj_id", "desc.flags",
                      "RGFX_OP_RENDER_SET_DEPTH_STORE_ACTION", "RGFX_OP_RENDER_SET_STENCIL_STORE_ACTION",
                      "RGFX_OP_RENDER_SET_COLOR_STORE_ACTION", "RGFX_OP_RENDER_SET_STENCIL_FRONT_REFERENCE_VALUE",
                      "RGFX_OP_RENDER_SET_VIEWPORT", "RGFX_OP_RENDER_SET_FRAGMENT_TEXTURES",
                      "RGFX_OP_COMPUTE_SET_TEXTURES", "RGFX_OP_RENDER_SET_FRAGMENT_BUFFER_OFFSET"):
            self.assertIn(field, scan)
        self.assertIn("%s%llux%llux%llu*%llux%llux%llu", scan)
        self.assertIn("(unsigned long long)d[2]", scan)
        self.assertIn("(unsigned long long)d[5]", scan)
        self.assertIn("[slot=%llu]", scan)
        self.assertIn("z#%llx@%u", scan)
        self.assertIn("[queue=0x%llx status=%u]", SOURCE)
        self.assertIn("RGFX_OP_COMPUTE_DISPATCH_THREADGROUPS_INDIRECT", scan)
        self.assertIn("icb-op=", scan)

    def test_creation_metadata_is_retained_before_the_window(self):
        self.assertIn("if (g_trace || g_draw_trace_window.enabled() || g_trace_pipelines)", SOURCE)
        self.assertIn("g_draw_trace_window.enabled() || header_at(at).type == RGFX_CMD_DEPTH_STENCIL_CREATE", SOURCE)
        for field in ("depth_states_[obj_id] = state", "texture_descriptors_[obj_id]",
                      "texture_views_[obj_id] = m", "buffer_lengths_[obj_id] = buffer.length",
                      "desc.array_length", "desc.sample_count", "desc.parent_obj_id",
                      "RGFX_CMD_OBJECT_DESTROY"):
            self.assertIn(field, SOURCE)
        self.assertIn("forget(depth_states_), forget(texture_descriptors_), forget(texture_views_), forget(texture_backings_)", SOURCE)
        self.assertIn("iterator->first.first >> RGFX_CONTEXT_OBJ_ID_SHIFT", SOURCE)

    def test_compute_buffer_bindings_use_range_wire_format(self):
        self.assertNotRegex(SOURCE, r"\bRGFX_OP_COMPUTE_SET_BUFFER\b")
        scan = SOURCE[SOURCE.index("void scan_posted("):SOURCE.index("// A completion's delivery:")]
        scalar = scan[scan.index("trace_draws && (h.tag == RGFX_OP_RENDER_SET_VERTEX_BUFFER ||"):
                      scan.index("trace_draws && (h.tag == RGFX_OP_RENDER_SET_VERTEX_BUFFERS ||")]
        self.assertIn("sizeof(RgfxOpSetBuffer)", scalar)
        self.assertNotIn("RGFX_OP_COMPUTE_SET_BUFFERS", scalar)
        ranged = scan[scan.index("trace_draws && (h.tag == RGFX_OP_RENDER_SET_VERTEX_BUFFERS ||"):
                      scan.index("trace_draws && (h.tag == RGFX_OP_RENDER_SET_VERTEX_BUFFER_OFFSET ||")]
        self.assertIn("g_draw_trace_window.enabled() && h.tag == RGFX_OP_COMPUTE_SET_BUFFERS", ranged)
        self.assertIn("RgfxOpBindRange range;", ranged)
        self.assertIn("sizeof(RgfxBufferBinding)", ranged)
        self.assertIn("RgfxBufferBinding binding;", ranged)
        self.assertIn("range.location + index", ranged)

    def test_sampler_metadata_includes_flags_filters_and_clamp_variants(self):
        self.assertIn("h.type == RGFX_CMD_SAMPLER_CREATE", SOURCE)
        self.assertIn("size >= RGFX_SAMPLER_CREATE_EXT_OFFSET + sizeof extension", SOURCE)
        self.assertIn("sampler_descriptors_[obj_id] = {sampler, extension}", SOURCE)
        self.assertIn("forget(buffer_lengths_), forget(sampler_descriptors_)", SOURCE)
        self.assertIn("sampler_descriptors_.erase(obj_id)", SOURCE)
        for field in ("desc.min_filter", "desc.mag_filter", "desc.mip_filter",
                      "desc.s_address_mode", "desc.t_address_mode", "desc.r_address_mode",
                      "desc.flags", "desc.lod_min_clamp_bits", "desc.lod_max_clamp_bits",
                      "extension.reduction_mode", "extension.lod_bias_bits"):
            self.assertIn(field, SOURCE)
        scan = SOURCE[SOURCE.index("void scan_posted("):SOURCE.index("// A completion's delivery:")]
        for stage in ("RENDER_SET_VERTEX", "RENDER_SET_FRAGMENT", "COMPUTE_SET"):
            self.assertIn(f"RGFX_OP_{stage}_SAMPLER_STATES", scan)
            self.assertIn(f"RGFX_OP_{stage}_SAMPLER_STATES_LOD_CLAMPS", scan)
        self.assertIn("clamped ? sizeof(RgfxSamplerLodBinding) : sizeof(RgfxSamplerBinding)", scan)
        self.assertIn("!truncated-sampler-range", scan)


class DrawTraceWindowBehavior(unittest.TestCase):
    def test_matching_delay_budget_and_argument_validation(self):
        compiler = shutil.which(os.environ.get("CXX", "c++"))
        if not compiler:
            self.skipTest("requires a host C++ compiler")
        harness = r'''
#include <cassert>
#include <cstdint>
#include <initializer_list>
#include <limits>
#include "gpu/host/draw_trace_window.hpp"

int main() {
  constexpr uint64_t second = 1000000000;
  DrawTraceWindow trace;
  assert(!trace.enabled());
  assert(!trace.wants("123 Minecraft"));
  assert(!trace.select("123 Minecraft", 0));
  assert(trace.configure("Minecraft", "2", "2"));
  assert(trace.enabled());
  assert(!trace.wants("123 minecraft"));
  assert(!trace.wants("123 MinecraftTrial"));
  assert(!trace.wants("123 NotMinecraft"));
  assert(!trace.wants("Minecraft"));
  assert(!trace.select("123 Other", 100 * second));
  assert(!trace.select("123 Minecraft", 0));
  assert(trace.peer("123 Minecraft"));
  assert(!trace.select("123 Minecraft", 2 * second - 1));
  assert(!trace.select("456 Minecraft", 100 * second));
  assert(trace.select("123 Minecraft", 2 * second));
  assert(!trace.select("123 Minecraft", 0));
  assert(trace.select("123 Minecraft", 3 * second));
  assert(!trace.wants("123 Minecraft"));
  assert(!trace.select("123 Minecraft", 4 * second));
  assert(trace.peer("123 Minecraft"));
  assert(trace.configure("Minecraft", "0", "2"));
  assert(trace.select("456 Minecraft", 10));
  assert(!trace.select("456 Minecraft", 9));
  assert(trace.select("456 Minecraft", 10));
  assert(!trace.wants("456 Minecraft"));
  assert(trace.configure("Minecraft", "0", "64"));
  for (unsigned index = 0; index < 64; ++index)
    assert(trace.select("999 Minecraft", std::numeric_limits<uint64_t>::max()));
  assert(!trace.select("999 Minecraft", std::numeric_limits<uint64_t>::max()));
  for (const char* delay : {"", "-1", "+1", "1s", "3601", "999999999999999999999999999"}) {
    DrawTraceWindow invalid;
    assert(!invalid.configure("Minecraft", delay, "1"));
    assert(!invalid.enabled());
  }
  for (const char* limit : {"", "0", "65", "-1", "+1", "1x", "999999999999999999999999999"}) {
    DrawTraceWindow invalid;
    assert(!invalid.configure("Minecraft", "0", limit));
    assert(!invalid.enabled());
  }
  DrawTraceWindow invalid;
  assert(!invalid.configure("", "0", "1"));
  assert(!invalid.configure("Minecraft", nullptr, "1"));
  assert(!invalid.configure("Minecraft", "0", nullptr));
  assert(invalid.configure("Minecraft", "3600", "1"));
  assert(!invalid.select("777 Minecraft", 100));
  assert(invalid.select("777 Minecraft", 3600 * second + 100));
}
'''
        with tempfile.TemporaryDirectory() as temporary:
            binary = str(Path(temporary) / "draw-trace-window")
            subprocess.run([compiler, "-x", "c++", "-std=c++17", "-Wall", "-Wextra",
                            "-Werror", "-UNDEBUG", "-I", str(ROOT), "-", "-o", binary],
                           input=harness, text=True, check=True, timeout=60)
            subprocess.run([binary], check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
