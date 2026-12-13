#pragma once

// CoreS3 touchscreen for Bench Partner.
//
// The audio loop on core 1 owns USB serial, I2S and touch input. The display task
// on core 0 only reads a copy of UiState and draws, so a slow SPI transfer never
// starves the microphone or speaker DMA buffers.

#include <M5Unified.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <math.h>

struct UiState {
  bool ready = false;            // the host relay finished its handshake
  bool audio = false;            // I2S codecs started
  bool echo = false;             // echo cancellation running
  bool local = true;             // status text set by the terminal, not the bridge
  char status[28] = "Starting";
  char mode[4] = "";             // "usb" or "sim"
  char volts[10] = "-";          // supply setpoint, volts
  char milliamps[10] = "-";      // last measured supply current, mA
  char output = '?';             // '1' on, '0' off, '?' unknown
  char token[33] = "";           // pending proposal token, empty when none
  bool armed = false;            // the spoken readback finished, "yes" is accepted
  uint32_t shownAt = 0;          // millis() when this proposal arrived
  uint32_t expiresAt = 0;        // millis() when the bridge drops it
  char prompt[360] = "";
  char notice[96] = "";
  uint32_t noticeUntil = 0;
};

namespace screen {

// Layout, in landscape pixels (rotation 1, 320 x 240).
constexpr int width = 320;
constexpr int buttonTop = 198;
constexpr int buttonHeight = 36;
constexpr int headerHeight = 30;
constexpr int orbTop = 26;
constexpr int orbWidth = 200;
constexpr int orbHeight = 110;
constexpr int offLeft = 246;            // OFF button on the confirmation screen
constexpr uint32_t confirmGuardMs = 600; // ignore Confirm taps right after the proposal appears

SemaphoreHandle_t lock = nullptr;
UiState state;
volatile uint16_t micLevel = 0;
volatile uint16_t speakerLevel = 0;

template <typename Edit>
void edit(Edit change) {
  xSemaphoreTake(lock, portMAX_DELAY);
  change(state);
  xSemaphoreGive(lock);
}

inline UiState snapshot() {
  xSemaphoreTake(lock, portMAX_DELAY);
  UiState copy = state;
  xSemaphoreGive(lock);
  return copy;
}

inline bool proposalVisible(const UiState& s, uint32_t now) {
  return s.ready && s.token[0] && static_cast<int32_t>(s.expiresAt - now) > 0;
}

// ---- colour helpers --------------------------------------------------------

struct Rgb {
  float r, g, b;
};

constexpr Rgb hex(uint32_t value) {
  return {float((value >> 16) & 255), float((value >> 8) & 255), float(value & 255)};
}

inline Rgb mix(Rgb a, Rgb b, float t) {
  return {a.r + (b.r - a.r) * t, a.g + (b.g - a.g) * t, a.b + (b.b - a.b) * t};
}

inline uint16_t c565(Rgb c) {
  return lgfx::color565(uint8_t(c.r), uint8_t(c.g), uint8_t(c.b));
}

inline uint16_t c565(uint32_t value) {
  return c565(hex(value));
}

constexpr uint32_t background = 0x0E1518;
constexpr uint32_t panel = 0x18242A;
constexpr uint32_t text = 0xE8F4F0;
constexpr uint32_t muted = 0x87989C;
constexpr uint32_t accent = 0x6FE3C6;
constexpr uint32_t amber = 0xE4AD5B;
constexpr uint32_t danger = 0xE36465;
constexpr uint32_t good = 0x51D995;

// Orb palettes follow the browser console (web/orb.js): shadow, body, rim.
struct Palette {
  Rgb shadow, body, rim;
};

enum class Mood { offline, idle, listening, hearing, thinking, speaking, error };

inline Palette paletteFor(Mood mood) {
  switch (mood) {
    case Mood::idle:      return {hex(0x103D46), hex(0x74BEAA), hex(0xCEFFE6)};
    case Mood::listening: return {hex(0x07525D), hex(0x2EDDB8), hex(0xB8F9FF)};
    case Mood::hearing:   return {hex(0x07525D), hex(0x3FF0C8), hex(0xE0FFFF)};
    case Mood::thinking:  return {hex(0x222058), hex(0x7D78DA), hex(0xC9CAFF)};
    case Mood::speaking:  return {hex(0x6C263C), hex(0xF38870), hex(0xFFE2AA)};
    case Mood::error:     return {hex(0x5D222F), hex(0xE36465), hex(0xFFC0A9)};
    default:              return {hex(0x263137), hex(0x677478), hex(0xA3ADB0)};
  }
}

// Bridge status words (desk.voice_status) and the label shown under the orb.
inline Mood moodFor(const UiState& s, const char** label) {
  struct Entry {
    const char* key;
    const char* label;
    Mood mood;
  };
  static const Entry entries[] = {
    {"idle", "Voice idle", Mood::idle},
    {"connecting", "Connecting", Mood::idle},
    {"listening", "Listening", Mood::listening},
    {"hearing", "Hearing you", Mood::hearing},
    {"thinking", "Checking", Mood::thinking},
    {"speaking", "Speaking", Mood::speaking},
    {"error", "Voice error", Mood::error},
  };
  *label = s.status;
  if (!s.audio) return Mood::error;
  if (s.local) return Mood::offline;
  for (const auto& entry : entries) {
    if (strcmp(entry.key, s.status) == 0) {
      *label = entry.label;
      return entry.mood;
    }
  }
  return Mood::idle;
}

// ---- static drawing --------------------------------------------------------

inline void button(M5GFX& gfx, int x, int y, int w, int h, const char* label, uint32_t edge, bool filled) {
  gfx.fillRoundRect(x, y, w, h, 8, c565(filled ? edge : panel));
  gfx.drawRoundRect(x, y, w, h, 8, c565(edge));
  gfx.setFont(&fonts::Font2);
  gfx.setTextDatum(middle_center);
  gfx.setTextColor(c565(filled ? background : edge));
  gfx.drawString(label, x + w / 2, y + h / 2 + 1);
}

// Greedy word wrap. Returns the number of lines needed, which can exceed maxLines.
inline int wrap(M5GFX& gfx, const char* source, int maxWidth, char lines[][96], int maxLines) {
  int count = 0;
  char current[96] = "";
  char word[96];
  const char* cursor = source;
  while (*cursor) {
    while (*cursor == ' ') ++cursor;
    if (!*cursor) break;
    size_t length = 0;
    while (cursor[length] && cursor[length] != ' ' && length + 1 < sizeof(word)) ++length;
    memcpy(word, cursor, length);
    word[length] = '\0';
    cursor += length;
    while (*cursor && *cursor != ' ') ++cursor;  // drop the tail of an absurdly long word

    char candidate[192];
    snprintf(candidate, sizeof(candidate), current[0] ? "%s %s" : "%s%s", current, word);
    if (current[0] && (gfx.textWidth(candidate) > maxWidth || strlen(candidate) >= sizeof(current))) {
      if (count < maxLines) strlcpy(lines[count], current, sizeof(lines[0]));
      ++count;
      strlcpy(current, word, sizeof(current));
    } else {
      strlcpy(current, candidate, sizeof(current));
    }
  }
  if (current[0]) {
    if (count < maxLines) strlcpy(lines[count], current, sizeof(lines[0]));
    ++count;
  }
  return count;
}

inline void drawHeader(M5GFX& gfx, const UiState& s) {
  gfx.fillRect(0, 0, width, headerHeight - 4, c565(background));
  gfx.setFont(&fonts::Font2);
  gfx.setTextDatum(middle_left);
  gfx.setTextColor(c565(accent));
  gfx.drawString("BENCH PARTNER", 10, 13);
  if (s.mode[0]) {
    const bool simulated = strcmp(s.mode, "sim") == 0;
    const uint32_t colour = simulated ? amber : accent;
    gfx.drawRoundRect(262, 4, 50, 19, 5, c565(colour));
    gfx.setTextDatum(middle_center);
    gfx.setTextColor(c565(colour));
    gfx.drawString(simulated ? "SIM" : "USB", 287, 14);
  }
  if (s.audio && !s.echo) {
    gfx.setFont(&fonts::Font0);
    gfx.setTextDatum(middle_left);
    gfx.setTextColor(c565(amber));
    gfx.drawString("no echo cancel", 140, 13);
  }
}

inline void drawStatusLine(M5GFX& gfx, const UiState& s, uint32_t now) {
  const int top = orbTop + orbHeight;
  gfx.fillRect(0, top, width, 36, c565(background));
  gfx.setFont(&fonts::Font2);
  gfx.setTextDatum(middle_center);
  if (s.notice[0] && static_cast<int32_t>(s.noticeUntil - now) > 0) {
    char lines[2][96];
    const int count = wrap(gfx, s.notice, width - 24, lines, 2);
    gfx.setTextColor(c565(amber));
    for (int index = 0; index < min(count, 2); ++index) {
      gfx.drawString(lines[index], width / 2, top + (count == 1 ? 17 : 9 + 17 * index));
    }
    return;
  }
  const char* label;
  const Mood mood = moodFor(s, &label);
  gfx.setTextColor(c565(mood == Mood::error ? danger : text));
  gfx.drawString(label, width / 2, top + 17);
}

inline void drawTelemetry(M5GFX& gfx, const UiState& s) {
  const int top = orbTop + orbHeight + 36;
  gfx.fillRect(0, top, width, buttonTop - top, c565(background));
  const char* titles[] = {"SET", "CURRENT", "OUTPUT"};
  char values[3][16];
  snprintf(values[0], sizeof(values[0]), strcmp(s.volts, "-") ? "%s V" : "--", s.volts);
  snprintf(values[1], sizeof(values[1]), strcmp(s.milliamps, "-") ? "%s mA" : "--", s.milliamps);
  strlcpy(values[2], s.output == '1' ? "ON" : s.output == '0' ? "OFF" : "--", sizeof(values[2]));
  const uint32_t colours[] = {text, text, s.output == '1' ? good : s.output == '0' ? muted : muted};
  for (int column = 0; column < 3; ++column) {
    const int x = 55 + column * 105;
    gfx.setFont(&fonts::Font0);
    gfx.setTextDatum(top_center);
    gfx.setTextColor(c565(muted));
    gfx.drawString(titles[column], x, top + 1);
    gfx.setFont(&fonts::Font2);
    gfx.setTextColor(c565(colours[column]));
    gfx.drawString(values[column], x, top + 11);
  }
}

inline void drawStatusButtons(M5GFX& gfx) {
  gfx.fillRect(0, buttonTop - 2, width, 240 - buttonTop + 2, c565(background));
  button(gfx, 8, buttonTop, 148, buttonHeight, "Interrupt", accent, false);
  button(gfx, 164, buttonTop, 148, buttonHeight, "Output off", danger, false);
}

inline void drawCountdown(M5GFX& gfx, const UiState& s, uint32_t now) {
  const int32_t left = static_cast<int32_t>(s.expiresAt - now);
  char label[12];
  snprintf(label, sizeof(label), "%ld s", static_cast<long>(max<int32_t>(0, (left + 999) / 1000)));
  gfx.fillRect(176, 0, offLeft - 180, headerHeight, c565(panel));
  gfx.setFont(&fonts::Font2);
  gfx.setTextDatum(middle_right);
  gfx.setTextColor(c565(muted));
  gfx.drawString(label, offLeft - 8, 15);
}

inline void drawProposal(M5GFX& gfx, const UiState& s, uint32_t now) {
  gfx.fillScreen(c565(background));
  gfx.fillRect(0, 0, width, headerHeight, c565(panel));
  gfx.setFont(&fonts::Font2);
  gfx.setTextDatum(middle_left);
  gfx.setTextColor(c565(amber));
  gfx.drawString("CONFIRM CHANGE", 10, 15);
  button(gfx, offLeft, 3, width - offLeft - 6, headerHeight - 6, "OFF", danger, true);
  drawCountdown(gfx, s, now);

  // Prefer the larger face. Fall back to a smaller one for long readbacks.
  static const lgfx::IFont* faces[] = {&fonts::DejaVu18, &fonts::Font2, &fonts::Font0};
  static const int heights[] = {22, 17, 10};
  const int top = headerHeight + 8;
  const int available = 166 - top;
  char lines[12][96];
  int count = 0;
  int face = 0;
  for (; face < 3; ++face) {
    gfx.setFont(faces[face]);
    count = wrap(gfx, s.prompt, width - 24, lines, 12);
    if (count <= 12 && count * heights[face] <= available) break;
  }
  if (face == 3) face = 2;
  gfx.setFont(faces[face]);
  gfx.setTextDatum(top_left);
  gfx.setTextColor(c565(text));
  for (int index = 0; index < min(count, available / heights[face]); ++index) {
    gfx.drawString(lines[index], 12, top + index * heights[face]);
  }

  gfx.setFont(&fonts::Font2);
  gfx.setTextDatum(middle_center);
  gfx.setTextColor(c565(s.armed ? accent : muted));
  gfx.drawString(s.armed ? "Say \"yes\" or tap Confirm" : "Tap Confirm, or say \"yes\" after the readback",
                 width / 2, 182);
  button(gfx, 8, buttonTop, 148, buttonHeight, "Cancel", muted, false);
  button(gfx, 164, buttonTop, 148, buttonHeight, "Confirm", good, true);
}

// ---- the orb ---------------------------------------------------------------

struct Orb {
  Rgb shadow = hex(0x263137), body = hex(0x677478), rim = hex(0xA3ADB0);
  float rx = 36, ry = 36, glow = 0;

  void draw(M5Canvas& canvas, Mood mood, uint32_t now) {
    const float t = now / 1000.0f;
    const float base = 36;
    const float mic = constrain((micLevel - 250) / 4000.0f, 0.0f, 1.0f);
    const float speaker = constrain((speakerLevel - 100) / 3000.0f, 0.0f, 1.0f);
    float targetX = base, targetY = base, targetGlow = 0.15f;
    switch (mood) {
      case Mood::listening:
        targetX = targetY = base * (1 + 0.04f * sinf(t * 2.1f));
        targetGlow = 0.25f;
        break;
      case Mood::hearing:  // stretches with your voice
        targetX = base * (1.10f + 0.30f * mic);
        targetY = base * (0.92f - 0.10f * mic);
        targetGlow = 0.35f + 0.4f * mic;
        break;
      case Mood::thinking:  // folds in while the bridge checks the command
        targetX = targetY = base * 0.76f;
        targetGlow = 0.2f;
        break;
      case Mood::speaking:
        targetX = targetY = base * (1.0f + 0.18f * speaker);
        targetGlow = 0.3f + 0.5f * speaker;
        break;
      case Mood::error:
        targetX = targetY = base * 0.9f;
        targetGlow = 0.1f;
        break;
      default:
        targetX = targetY = base * (0.92f + 0.03f * sinf(t * 1.3f));
        targetGlow = 0.08f;
    }
    const Palette target = paletteFor(mood);
    shadow = mix(shadow, target.shadow, 0.14f);
    body = mix(body, target.body, 0.14f);
    rim = mix(rim, target.rim, 0.14f);
    rx += (targetX - rx) * 0.35f;
    ry += (targetY - ry) * 0.35f;
    glow += (targetGlow - glow) * 0.3f;

    const Rgb back = hex(background);
    const int cx = orbWidth / 2, cy = orbHeight / 2;
    canvas.fillSprite(c565(back));
    // Halo, then shells that move toward the upper-left light source.
    canvas.fillEllipse(cx, cy, int(rx * 1.24f), int(ry * 1.24f), c565(mix(back, body, 0.10f + 0.25f * glow)));
    canvas.fillEllipse(cx, cy, int(rx * 1.10f), int(ry * 1.10f), c565(mix(back, body, 0.20f + 0.35f * glow)));
    constexpr int shells = 8;
    for (int index = 0; index < shells; ++index) {
      const float f = index / float(shells - 1);
      const Rgb colour = f < 0.6f ? mix(shadow, body, f / 0.6f) : mix(body, rim, (f - 0.6f) / 0.4f);
      const float scale = 1.0f - 0.78f * f;
      canvas.fillEllipse(int(cx - rx * 0.28f * f), int(cy - ry * 0.32f * f),
                         max(1, int(rx * scale)), max(1, int(ry * scale)), c565(colour));
    }
    if (mood == Mood::thinking) {
      for (int dot = 0; dot < 3; ++dot) {
        const float angle = t * 4.2f + dot * 2.0944f;
        canvas.fillCircle(int(cx + cosf(angle) * base * 1.25f), int(cy + sinf(angle) * base * 1.25f), 3, c565(rim));
      }
    }
  }
};

// ---- display task ------------------------------------------------------------

void task(void*) {
  M5GFX& gfx = M5.Display;
  M5Canvas canvas(&gfx);
  canvas.setColorDepth(16);
  canvas.setPsram(false);
  if (!canvas.createSprite(orbWidth, orbHeight)) {
    canvas.setPsram(true);
    canvas.createSprite(orbWidth, orbHeight);
  }
  Orb orb;
  UiState shown;
  bool first = true;
  bool showingProposal = false;
  bool noticeShown = false;
  uint32_t countdownSecond = 0;

  for (;;) {
    const uint32_t now = millis();
    const UiState s = snapshot();
    const bool proposal = proposalVisible(s, now);
    const bool noticeActive = s.notice[0] && static_cast<int32_t>(s.noticeUntil - now) > 0;

    if (proposal) {
      const bool changed = first || !showingProposal || strcmp(s.token, shown.token) != 0 ||
                           s.armed != shown.armed || strcmp(s.prompt, shown.prompt) != 0;
      if (changed) {
        drawProposal(gfx, s, now);
        countdownSecond = (s.expiresAt - now) / 1000;
      } else if ((s.expiresAt - now) / 1000 != countdownSecond) {
        countdownSecond = (s.expiresAt - now) / 1000;
        drawCountdown(gfx, s, now);
      }
      showingProposal = true;
      shown = s;
      first = false;
      vTaskDelay(pdMS_TO_TICKS(50));
      continue;
    }

    if (first || showingProposal) {
      gfx.fillScreen(c565(background));
      drawHeader(gfx, s);
      drawStatusLine(gfx, s, now);
      drawTelemetry(gfx, s);
      drawStatusButtons(gfx);
    } else {
      if (strcmp(s.mode, shown.mode) || s.echo != shown.echo || s.audio != shown.audio) drawHeader(gfx, s);
      if (strcmp(s.status, shown.status) || s.local != shown.local || s.audio != shown.audio ||
          noticeActive != noticeShown || strcmp(s.notice, shown.notice)) {
        drawStatusLine(gfx, s, now);
      }
      if (strcmp(s.volts, shown.volts) || strcmp(s.milliamps, shown.milliamps) || s.output != shown.output) {
        drawTelemetry(gfx, s);
      }
    }
    showingProposal = false;
    noticeShown = noticeActive;
    shown = s;
    first = false;

    const char* label;
    orb.draw(canvas, moodFor(s, &label), now);
    canvas.pushSprite((width - orbWidth) / 2, orbTop);
    vTaskDelay(pdMS_TO_TICKS(40));
  }
}

inline void begin() {
  lock = xSemaphoreCreateMutex();
  // Core 0 keeps drawing away from the audio loop, which Arduino runs on core 1.
  xTaskCreatePinnedToCore(task, "screen", 12288, nullptr, 1, nullptr, 0);
}

}  // namespace screen
