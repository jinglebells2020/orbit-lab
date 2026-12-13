#pragma once

#include <M5Unified.h>
#include <driver/i2s_std.h>

// CoreS3 codec setup adapted from M5Unified 0.3.1 (MIT).
// See LICENSE.M5Unified in this folder.
struct CoreS3Audio {
  i2s_chan_handle_t tx = nullptr;
  i2s_chan_handle_t rx = nullptr;

  bool begin(uint32_t rate) {
    if (M5.getBoard() != m5::board_t::board_M5StackCoreS3 || rate != 24000) return false;
    // Both codecs share BCLK/LRCLK. Allocate them as one duplex I2S bus.
    i2s_chan_config_t channel = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_1, I2S_ROLE_MASTER);
    channel.dma_desc_num = 4;
    channel.dma_frame_num = 240;
    channel.auto_clear = true;
    if (i2s_new_channel(&channel, &tx, &rx) != ESP_OK) return false;

    i2s_std_config_t config = {};
    config.clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(rate);
    config.slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO);
    config.gpio_cfg.mclk = GPIO_NUM_0;
    config.gpio_cfg.bclk = GPIO_NUM_34;
    config.gpio_cfg.ws = GPIO_NUM_33;
    config.gpio_cfg.dout = GPIO_NUM_13;
    config.gpio_cfg.din = GPIO_NUM_14;
    return i2s_channel_init_std_mode(tx, &config) == ESP_OK &&
      i2s_channel_init_std_mode(rx, &config) == ESP_OK &&
      i2s_channel_enable(rx) == ESP_OK &&
      i2s_channel_enable(tx) == ESP_OK &&
      configureCodecs();
  }

private:
  static constexpr uint32_t i2cRate = 400000;

  static bool configureCodecs() {
    // ES7210. Power MIC1/MIC2 and use the shared Philips I2S clocks.
    constexpr uint8_t adc[][2] = {
      {0x00, 0xFF}, {0x00, 0x41}, {0x01, 0x1F}, {0x06, 0x00}, {0x07, 0x20}, {0x08, 0x10},
      {0x09, 0x30}, {0x0A, 0x30}, {0x20, 0x0A}, {0x21, 0x2A}, {0x22, 0x0A}, {0x23, 0x2A},
      {0x02, 0xC1}, {0x04, 0x01}, {0x05, 0x00}, {0x11, 0x60}, {0x40, 0x42}, {0x41, 0x70},
      {0x42, 0x70}, {0x43, 0x1B}, {0x44, 0x1B}, {0x45, 0x00}, {0x46, 0x00}, {0x47, 0x00},
      {0x48, 0x00}, {0x49, 0x00}, {0x4A, 0x00}, {0x4B, 0x00}, {0x4C, 0xFF}, {0x01, 0x14},
    };
    for (const auto& item : adc) {
      if (!M5.In_I2C.writeRegister8(0x40, item[0], item[1], i2cRate)) return false;
    }

    // AW9523 speaker rail, then AW88298 amplifier in 24 kHz mode.
    if (!M5.In_I2C.bitOn(0x58, 0x02, 0x04, i2cRate)) return false;
    constexpr uint16_t amp[][2] = {
      {0x61, 0x0673}, {0x04, 0x4040}, {0x05, 0x0008}, {0x06, 0x14C5}, {0x0C, 0x0064},
    };
    for (const auto& item : amp) {
      const uint8_t bytes[] = {static_cast<uint8_t>(item[1] >> 8), static_cast<uint8_t>(item[1])};
      if (!M5.In_I2C.writeRegister(0x36, static_cast<uint8_t>(item[0]), bytes, sizeof(bytes), i2cRate)) return false;
    }
    return true;
  }
};
