// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once

#include <cstdint>
#include <string>
#include <string_view>

class DrawTraceWindow {
 public:
  bool configure(std::string_view client, const char* delay, const char* limit) {
    uint32_t seconds = 0, buffers = 0;
    if (client.empty() || !number(delay, 3600, seconds) || !number(limit, 64, buffers) || !buffers)
      return false;
    client_ = client;
    peer_.clear();
    delay_ns_ = static_cast<uint64_t>(seconds) * 1000000000;
    limit_ = buffers;
    captured_ = 0;
    started_ = false;
    return true;
  }

  bool enabled() const { return limit_ != 0; }

  bool wants(std::string_view peer) const {
    if (!enabled() || captured_ == limit_) return false;
    if (started_) return peer == peer_;
    const auto space = peer.find(' ');
    return space != std::string_view::npos && peer.substr(space + 1) == client_;
  }

  bool select(std::string_view peer, uint64_t now_ns) {
    if (!wants(peer)) return false;
    if (!started_) {
      peer_ = peer;
      first_ns_ = now_ns;
      started_ = true;
    }
    if (now_ns < first_ns_ || now_ns - first_ns_ < delay_ns_) return false;
    ++captured_;
    return true;
  }

  bool peer(std::string_view name) const { return started_ && name == peer_; }

 private:
  static bool number(const char* text, uint32_t maximum, uint32_t& result) {
    if (!text || !*text) return false;
    uint32_t value = 0;
    for (const char* digit = text; *digit; ++digit) {
      if (*digit < '0' || *digit > '9') return false;
      const uint32_t next = static_cast<uint32_t>(*digit - '0');
      if (value > maximum / 10 || (value == maximum / 10 && next > maximum % 10)) return false;
      value = value * 10 + next;
    }
    result = value;
    return true;
  }

  std::string client_, peer_;
  uint64_t delay_ns_ = 0, first_ns_ = 0;
  uint32_t limit_ = 0, captured_ = 0;
  bool started_ = false;
};
