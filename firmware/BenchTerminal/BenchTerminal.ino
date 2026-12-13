// M5Stack CoreS3 USB voice terminal. API credentials stay on the computer.
//
// Serial protocol, one ASCII line per message at 921600 baud (see bench/m5.py):
//   host -> CoreS3  HELLO 1 | K | R | Q | S <voice status> | N <notice>
//                   B <usb|sim> <setpoint V|-> <current mA|-> <1|0|?>
//                   V - | V <token> <armed 0|1> <ms left> <readback text>
//                   C <tag> <base64 PCM> | E <tag> <samples> | X <tag>
//   CoreS3 -> host  H BENCH_CORES3 1 | A <base64 PCM> | P <tag> <samples>
//                   I (interrupt) | O (output off) | Y <token> (confirm) | D <token> (cancel)
#include <Arduino.h>
#include <M5Unified.h>
#include <driver/i2s_std.h>
#include <mbedtls/base64.h>
#include "CoreS3Audio.h"
#include "EchoCleaner.h"
#include "Screen.h"

namespace {
constexpr size_t sampleRate = 24000;
constexpr size_t block = 240;
constexpr size_t writeFrame = block * 2;
constexpr size_t ringCapacity = sampleRate * 21;
constexpr uint32_t baud = 921600;
constexpr uint32_t drainMs = 60;
constexpr uint32_t noticeMs = 5000;

CoreS3Audio audio;
EchoCleaner echo;
int16_t* ring = nullptr;
size_t head = 0;
size_t queued = 0;
size_t sent = 0;
size_t expected = 0;
uint32_t lastWrite = 0;
uint32_t lastHost = 0;
char tag[33] = {};
char line[1500] = {};
size_t lineLength = 0;
bool overlong = false;
bool ready = false;
bool damaged = false;
bool ended = false;
bool available = false;
bool echoEnabled = false;

// A status the terminal sets itself, such as "USB disconnected".
void setLocal(const char* status) {
  screen::edit([&](UiState& s) {
    s.ready = ready;
    s.local = true;
    strlcpy(s.status, status, sizeof(s.status));
    if (!ready) s.token[0] = '\0';
  });
}

bool isToken(const char* value, size_t length) {
  return length == 32 && strspn(value, "0123456789abcdef") >= 32;
}

void clearPlayback() {
  head = queued = sent = expected = 0;
  tag[0] = '\0';
  ended = damaged = false;
}

bool selectTag(const char* incoming) {
  if (strlen(incoming) != 32 || strspn(incoming, "0123456789abcdef") != 32) return false;
  if (strcmp(tag, incoming) != 0) {
    clearPlayback();
    memcpy(tag, incoming, sizeof(tag));
  }
  return true;
}

// "B usb 5.00 12.00 1"
void handleTelemetry(const char* value) {
  char mode[8] = "", volts[16] = "", milliamps[16] = "", output[4] = "";
  if (sscanf(value, "%7s %15s %15s %3s", mode, volts, milliamps, output) != 4) return;
  screen::edit([&](UiState& s) {
    strlcpy(s.mode, mode, sizeof(s.mode));
    strlcpy(s.volts, volts, sizeof(s.volts));
    strlcpy(s.milliamps, milliamps, sizeof(s.milliamps));
    s.output = output[0] == '1' || output[0] == '0' ? output[0] : '?';
  });
}

// "V -" or "V <token> <armed> <ms left> <prompt>"
void handleProposal(char* value) {
  if (strcmp(value, "-") == 0) {
    screen::edit([](UiState& s) { s.token[0] = '\0'; });
    return;
  }
  char* armed = strchr(value, ' ');
  if (!armed || !isToken(value, armed - value)) return;
  *armed++ = '\0';
  char* left = strchr(armed, ' ');
  if (!left) return;
  *left++ = '\0';
  char* prompt = strchr(left, ' ');
  if (!prompt) return;
  *prompt++ = '\0';
  const uint32_t now = millis();
  const uint32_t remaining = min<uint32_t>(strtoul(left, nullptr, 10), 120000);
  screen::edit([&](UiState& s) {
    if (strcmp(s.token, value) != 0) s.shownAt = now;
    strlcpy(s.token, value, sizeof(s.token));
    s.armed = armed[0] == '1';
    s.expiresAt = now + remaining;
    strlcpy(s.prompt, prompt, sizeof(s.prompt));
  });
}

void handleLine(char* value) {
  if (strcmp(value, "HELLO 1") == 0 && available) {
    clearPlayback();
    Serial.println("H BENCH_CORES3 1");
    setLocal("Connecting...");
  } else if (strcmp(value, "K") == 0) {
    lastHost = millis();
  } else if (strcmp(value, "R") == 0) {
    lastHost = millis();
    ready = available;
    screen::edit([](UiState& s) {
      s.ready = ready;
      s.local = false;
      strlcpy(s.status, "listening", sizeof(s.status));
    });
  } else if (strcmp(value, "Q") == 0) {
    ready = false;
    clearPlayback();
    setLocal("Connect USB bridge");
  } else if (strncmp(value, "S ", 2) == 0) {
    screen::edit([&](UiState& s) {
      s.local = false;
      strlcpy(s.status, value + 2, sizeof(s.status));
    });
  } else if (strncmp(value, "B ", 2) == 0) {
    handleTelemetry(value + 2);
  } else if (strncmp(value, "V ", 2) == 0) {
    handleProposal(value + 2);
  } else if (strncmp(value, "N ", 2) == 0) {
    const uint32_t now = millis();
    screen::edit([&](UiState& s) {
      strlcpy(s.notice, value + 2, sizeof(s.notice));
      s.noticeUntil = now + noticeMs;
    });
  } else if (ready && strncmp(value, "X ", 2) == 0 && strcmp(tag, value + 2) == 0) {
    clearPlayback();
  } else if (ready && (value[0] == 'C' || value[0] == 'E') && value[1] == ' ') {
    char* incoming = value + 2;
    char* payload = strchr(incoming, ' ');
    if (!payload) return;
    *payload++ = '\0';
    if (!selectTag(incoming)) return;
    if (value[0] == 'E') {
      expected = strtoul(payload, nullptr, 10);
      ended = true;
      return;
    }

    int16_t pcm[480];
    size_t bytes = 0;
    const int result = mbedtls_base64_decode(reinterpret_cast<unsigned char*>(pcm), sizeof(pcm), &bytes,
      reinterpret_cast<const unsigned char*>(payload), strlen(payload));
    if (result || bytes % 2 || (bytes / 2) + queued > ringCapacity) {
      damaged = true;
      return;
    }
    for (size_t index = 0; index < bytes / 2; ++index) {
      ring[(head + queued++) % ringCapacity] = pcm[index];
    }
  }
}

void readSerial() {
  for (size_t read = 0; read < 8192 && Serial.available(); ++read) {
    const char value = Serial.read();
    if (value == '\n') {
      line[lineLength] = '\0';
      if (!overlong) handleLine(line);
      lineLength = 0;
      overlong = false;
    } else if (value != '\r') {
      if (lineLength + 1 < sizeof(line)) line[lineLength++] = value;
      else overlong = true;
    }
  }
}

void sendMic(const int16_t* mono, size_t samples) {
  if (!ready) return;
  unsigned char envelope[650];
  envelope[0] = 'A';
  envelope[1] = ' ';
  size_t encoded = 0;
  if (mbedtls_base64_encode(envelope + 2, sizeof(envelope) - 3, &encoded,
      reinterpret_cast<const unsigned char*>(mono), samples * sizeof(int16_t)) == 0) {
    envelope[encoded + 2] = '\n';
    Serial.write(envelope, encoded + 3);
  }
}

// Peak-hold level for the orb. Only every fourth frame is sampled to keep it cheap.
void meter(volatile uint16_t& level, const int16_t* stereo, size_t frames) {
  uint32_t sum = 0;
  size_t count = 0;
  for (size_t index = 0; index < frames; index += 4, ++count) sum += abs(stereo[index * 2]);
  const uint16_t now = count ? sum / count : 0;
  const uint16_t held = level - level / 8;
  level = now > held ? now : held;
}

void audioTick() {
  int16_t input[writeFrame] = {};
  size_t read = 0;
  i2s_channel_read(audio.rx, input, sizeof(input), &read, 22);

  int16_t output[writeFrame] = {};
  const size_t payload = min(queued, block);
  for (size_t index = 0; index < payload; ++index) {
    // Keep the on-board speaker quiet enough for close-range speech.
    const int16_t value = ring[(head + index) % ringCapacity] / 4;
    output[index * 2] = output[index * 2 + 1] = value;
  }
  size_t written = 0;
  const esp_err_t result = i2s_channel_write(audio.tx, output, sizeof(output), &written, 13);
  head = (head + payload) % ringCapacity;
  queued -= payload;
  if (payload) {
    lastWrite = millis();
    if (result == ESP_OK && written == sizeof(output)) sent += payload;
    else damaged = true;
  }
  meter(screen::micLevel, input, block);
  meter(screen::speakerLevel, output, block);
  // Feed the actual scaled speaker signal as the reference for the next acoustic echo.
  if (echoEnabled) {
    echo.pushStereo(input, output, block, sendMic);
  } else if (ready) {
    int16_t mono[block];
    for (size_t index = 0; index < block; ++index) {
      mono[index] = (static_cast<int32_t>(input[index * 2]) + input[index * 2 + 1]) / 2;
    }
    sendMic(mono, block);
  }
  if (ended && queued == 0 && millis() - lastWrite >= drainMs) {
    Serial.printf("P %s %u\n", tag, !damaged && sent == expected ? static_cast<unsigned>(sent) : 0U);
    clearPlayback();
  }
}

void handleTouch() {
  const auto touch = M5.Touch.getDetail();
  if (!ready || !touch.wasPressed()) return;
  const uint32_t now = millis();
  const UiState s = screen::snapshot();

  if (screen::proposalVisible(s, now)) {
    if (touch.y < screen::headerHeight && touch.x >= screen::offLeft) {
      Serial.println("O");
    } else if (touch.y >= screen::buttonTop - 6) {
      const bool approve = touch.x >= 160;
      // A finger still resting where the old screen had a button must not approve.
      if (approve && now - s.shownAt < screen::confirmGuardMs) return;
      Serial.printf("%c %s\n", approve ? 'Y' : 'D', s.token);
      screen::edit([&](UiState& state) {
        if (strcmp(state.token, s.token) == 0) state.token[0] = '\0';
      });
    }
    return;
  }

  if (touch.y >= screen::buttonTop - 6) {
    if (touch.x < 160) {
      clearPlayback();
      Serial.println("I");
    } else {
      Serial.println("O");
    }
  }
}
} // namespace

void setup() {
  auto config = M5.config();
  config.internal_mic = false;
  config.internal_spk = false;
  M5.begin(config);
  M5.Display.setRotation(1);
  Serial.setRxBufferSize(16384);
  Serial.setTxBufferSize(8192);
  Serial.begin(baud);
  Serial.setTxTimeoutMs(10);
  ring = static_cast<int16_t*>(ps_malloc(ringCapacity * sizeof(int16_t)));
  available = ring != nullptr && audio.begin(sampleRate);
  echoEnabled = available && echo.begin();
  screen::state.audio = available;
  screen::state.echo = echoEnabled;
  strlcpy(screen::state.status, available ? "Connect USB bridge" : "Audio setup failed", sizeof(screen::state.status));
  screen::begin();
}

void loop() {
  readSerial();
  M5.update();
  if (ready && millis() - lastHost > 2300) {
    ready = false;
    clearPlayback();
    setLocal("USB disconnected");
  }
  handleTouch();
  if (available) audioTick();
  else delay(10);
}
