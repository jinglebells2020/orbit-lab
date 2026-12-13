#pragma once

#include <esp_aec.h>
#include <esp_heap_caps.h>

// arduino-esp32 3.3.7 defines this in esp_aec.h. Later ESP-SR releases dropped the
// macro but still require 16 kHz, so the value is fixed here for both.
#ifndef AEC_SAMPLE_RATE
#define AEC_SAMPLE_RATE 16000
#endif

// ESP-SR's echo canceller expects 16 kHz. The I2S and USB streams stay at 24 kHz.
class EchoCleaner {
public:
  bool begin() {
    handle = aec_create(AEC_SAMPLE_RATE, 4, 1, AEC_MODE_VOIP_LOW_COST);
    if (!handle) return false;
    const int requested = aec_get_chunksize(handle);
    if (requested <= 0 || requested > 2048 || requested % 2 != 0) {
      aec_destroy(handle);
      return false;
    }
    frameSize = requested;
    const size_t bytes = frameSize * sizeof(int16_t);
    mic = static_cast<int16_t*>(heap_caps_aligned_alloc(16, bytes, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
    reference = static_cast<int16_t*>(heap_caps_aligned_alloc(16, bytes, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
    cleaned = static_cast<int16_t*>(heap_caps_aligned_alloc(16, bytes, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
    if (mic && reference && cleaned) return true;
    heap_caps_free(mic);
    heap_caps_free(reference);
    heap_caps_free(cleaned);
    aec_destroy(handle);
    return false;
  }

  void pushStereo(const int16_t* input, const int16_t* output, size_t frames,
                  void (*send)(const int16_t*, size_t)) {
    for (size_t index = 0; index + 2 < frames; index += 3) {
      push(average(input, index), output[2 * index], send);
      push((average(input, index + 1) + average(input, index + 2)) / 2,
           (static_cast<int32_t>(output[2 * index + 2]) + output[2 * index + 4]) / 2, send);
    }
  }

private:
  static constexpr size_t usbBlock = 240;
  aec_handle_t* handle = nullptr;
  int16_t* mic = nullptr;
  int16_t* reference = nullptr;
  int16_t* cleaned = nullptr;
  size_t frameSize = 0;
  size_t collected = 0;

  static int32_t average(const int16_t* stereo, size_t index) {
    return (static_cast<int32_t>(stereo[2 * index]) + stereo[2 * index + 1]) / 2;
  }

  void push(int16_t input, int16_t rendered, void (*send)(const int16_t*, size_t)) {
    mic[collected] = input;
    reference[collected++] = rendered;
    if (collected != frameSize) return;

    aec_process(handle, mic, reference, cleaned);
    int16_t pcm[usbBlock];
    size_t stored = 0;
    for (size_t index = 0; index < frameSize; index += 2) {
      const int32_t first = cleaned[index];
      const int32_t second = cleaned[index + 1];
      const int32_t next = index + 2 < frameSize ? cleaned[index + 2] : second;
      pcm[stored++] = first;
      pcm[stored++] = (first + 2 * second) / 3;
      pcm[stored++] = (2 * second + next) / 3;
      if (stored == usbBlock) {
        send(pcm, stored);
        stored = 0;
      }
    }
    if (stored) send(pcm, stored);
    collected = 0;
  }
};
