#include "ers_tx.hpp"

#include <cstring>
#include <vector>

#include "driver/gpio.h"
#include "driver/rmt_tx.h"
#include "esp_log.h"
#include "esp_rom_sys.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char *TAG = "ers_tx";

bool ERSTransmitter::build_frame(int frame_index, int mode, int setpoint,
                                 int battery, ERSFrame *out) {
    if (mode != 0 && mode != 3 && mode != 4) return false;
    if (setpoint < 0 || setpoint > 100) return false;
    if (battery != 0 && battery != 1) return false;
    uint8_t *f = out->data;
    std::memset(f, 0, 16);
    f[0] = 0x00;
    f[1] = 0x00;
    f[2] = 0x7E;
    f[3] = ERS_BOILER_ID_HIGH;
    f[4] = ERS_BOILER_ID_LOW;
    f[5] = 0x00;
    f[6] = 0x20;
    f[7] = 0x00;
    f[8] = (uint8_t)frame_index;
    f[9] = frame_index == 2 ? (uint8_t)mode : (uint8_t)(0x80 | mode);
    f[10] = (uint8_t)setpoint;
    f[11] = (uint8_t)battery;
    int sum = 0;
    for (int i = 3; i < 12; ++i) sum += f[i];
    uint16_t checksum = (uint16_t)((-sum) & 0xFFFF);
    f[12] = (uint8_t)(checksum >> 8);
    f[13] = (uint8_t)(checksum & 0xFF);
    f[14] = 0xFF;
    f[15] = frame_index == 2 ? 0x00 : 0x80;
    return true;
}

int ERSTransmitter::build_durations(const ERSFrame &frame, uint16_t *out,
                                    int max_out) {
    int count = 0;
    int state = 0;
    int bitstuff_count = 0;
    int cur_level = -1;
    int cur_cells = 0;

    auto push_cell = [&](int level) {
        if (level == cur_level) {
            ++cur_cells;
        } else {
            if (cur_cells > 0 && count < max_out) {
                out[count++] = (uint16_t)(cur_cells * ERS_HALF_BIT_US);
            }
            cur_level = level;
            cur_cells = 1;
        }
    };

    for (int byte_index = 1; byte_index <= 16; ++byte_index) {
        uint8_t value = frame.data[byte_index - 1];
        for (int n = 0; n < 8; ++n) {
            int bit = (value >> n) & 1;
            state ^= 1;
            push_cell(state);
            if (bit) state ^= 1;
            push_cell(state);
            if (byte_index >= 4 && byte_index <= 14) {
                if (bit) bitstuff_count++;
                else bitstuff_count = 0;
                if (bitstuff_count >= 5) {
                    state ^= 1;
                    push_cell(state);
                    push_cell(state);
                    bitstuff_count = 0;
                }
            }
        }
    }
    if (cur_cells > 0 && count < max_out) {
        out[count++] = (uint16_t)(cur_cells * ERS_HALF_BIT_US);
    }
    return count;
}

ERSTransmitter::ERSTransmitter() {
    gpio_config_t io = {};
    io.pin_bit_mask = 1ULL << pin_;
    io.mode = GPIO_MODE_OUTPUT;
    io.pull_up_en = GPIO_PULLUP_DISABLE;
    io.pull_down_en = GPIO_PULLDOWN_DISABLE;
    io.intr_type = GPIO_INTR_DISABLE;
    gpio_config(&io);
    gpio_set_level((gpio_num_t)pin_, 0);
    begin();
}

ERSTransmitter::~ERSTransmitter() { close(); }

bool ERSTransmitter::begin() {
    if (rmt_ready_) return true;
#if CONFIG_ERS_QEMU_TEST
    // Le peripherique RMT n'est pas emule par QEMU : utiliser le repli logiciel.
    ESP_LOGI(TAG, "QEMU TEST: RMT non emule, repli logiciel GPIO %d", pin_);
    return false;
#else
    rmt_tx_channel_config_t chan_cfg = {};
    chan_cfg.gpio_num = (gpio_num_t)pin_;
    chan_cfg.clk_src = RMT_CLK_SRC_DEFAULT;
    chan_cfg.resolution_hz = 1000000;  // 1 tick = 1 us
    chan_cfg.mem_block_symbols = 64;
    chan_cfg.trans_queue_depth = 4;
    rmt_channel_handle_t chan = nullptr;
    esp_err_t err = rmt_new_tx_channel(&chan_cfg, &chan);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "RMT indisponible (%s), repli logiciel", esp_err_to_name(err));
        return false;
    }
    rmt_copy_encoder_config_t enc_cfg = {};
    rmt_encoder_handle_t enc = nullptr;
    err = rmt_new_copy_encoder(&enc_cfg, &enc);
    if (err != ESP_OK) {
        rmt_del_channel(chan);
        return false;
    }
    err = rmt_enable(chan);
    if (err != ESP_OK) {
        rmt_del_encoder(enc);
        rmt_del_channel(chan);
        return false;
    }
    rmt_chan_ = chan;
    rmt_encoder_ = enc;
    rmt_ready_ = true;
    return true;
#endif
}

void ERSTransmitter::close() {
    if (rmt_ready_) {
        rmt_disable((rmt_channel_handle_t)rmt_chan_);
        rmt_del_encoder((rmt_encoder_handle_t)rmt_encoder_);
        rmt_del_channel((rmt_channel_handle_t)rmt_chan_);
        rmt_chan_ = nullptr;
        rmt_encoder_ = nullptr;
        rmt_ready_ = false;
    }
    gpio_set_level((gpio_num_t)pin_, 0);
}

bool ERSTransmitter::send_frame_rmt(const ERSFrame &frame) {
    if (!rmt_ready_) return false;
    uint16_t durations[256];
    int n = build_durations(frame, durations, 256);
    int nsym = (n + 1) / 2;
    std::vector<rmt_symbol_word_t> symbols(nsym);
    for (int i = 0; i < nsym; ++i) {
        rmt_symbol_word_t sym = {};
        int d0 = durations[2 * i];
        int d1 = (2 * i + 1 < n) ? durations[2 * i + 1] : 0;
        sym.duration0 = (uint16_t)d0;
        sym.level0 = 1;  // premier demi-bit HIGH
        sym.duration1 = (uint16_t)d1;
        sym.level1 = 0;  // alternance LOW
        symbols[i] = sym;
    }
    rmt_transmit_config_t tx_cfg = {};
    tx_cfg.loop_count = 0;
    tx_cfg.flags.eot_level = 0;
    esp_err_t err = rmt_transmit((rmt_channel_handle_t)rmt_chan_,
                                 (rmt_encoder_handle_t)rmt_encoder_,
                                 symbols.data(),
                                 symbols.size() * sizeof(rmt_symbol_word_t),
                                 &tx_cfg);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "RMT transmit err %s", esp_err_to_name(err));
        return false;
    }
    err = rmt_tx_wait_all_done((rmt_channel_handle_t)rmt_chan_, 1000);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "RMT TIMEOUT");
        return false;
    }
    return true;
}

void ERSTransmitter::write_bit_soft(int bit, int state, int *bitstuff_count) {
    (void)bit;
    (void)state;
    (void)bitstuff_count;
}

void ERSTransmitter::send_frame_soft(const ERSFrame &frame) {
    int state = 0;
    int bitstuff_count = 0;
    auto write_cell = [&](int level) {
        gpio_set_level((gpio_num_t)pin_, level);
        esp_rom_delay_us(ERS_HALF_BIT_US);
    };
    auto write_bit = [&](int bit) {
        state ^= 1;
        write_cell(state);
        if (bit) state ^= 1;
        write_cell(state);
    };
    for (int byte_index = 1; byte_index <= 16; ++byte_index) {
        uint8_t value = frame.data[byte_index - 1];
        for (int n = 0; n < 8; ++n) {
            int bit = (value >> n) & 1;
            write_bit(bit);
            if (byte_index >= 4 && byte_index <= 14) {
                if (bit) bitstuff_count++;
                else bitstuff_count = 0;
                if (bitstuff_count >= 5) {
                    write_bit(0);
                    bitstuff_count = 0;
                }
            }
        }
    }
    gpio_set_level((gpio_num_t)pin_, 0);
}

bool ERSTransmitter::send_frame(const ERSFrame &frame) {
    if (rmt_ready_ && send_frame_rmt(frame)) return true;
    send_frame_soft(frame);
    return true;
}

void ERSTransmitter::send_group(int mode, int setpoint, int battery) {
    ERSFrame frames[3];
    if (!build_frame(0, mode, setpoint, battery, &frames[0])) return;
    build_frame(1, mode, setpoint, battery, &frames[1]);
    build_frame(2, mode, setpoint, battery, &frames[2]);
    for (int idx = 0; idx < 3; ++idx) {
        int64_t start_us = esp_timer_get_time();
        send_frame(frames[idx]);
        if (idx < 2) {
            int64_t deadline = start_us + ERS_FRAME_INTERVAL_US;
            while (esp_timer_get_time() < deadline) {
                int64_t remaining = deadline - esp_timer_get_time();
                if (remaining > 2000) {
                    vTaskDelay(pdMS_TO_TICKS(1));
                } else {
                    esp_rom_delay_us(50);
                }
            }
        }
    }
    gpio_set_level((gpio_num_t)pin_, 0);
}
