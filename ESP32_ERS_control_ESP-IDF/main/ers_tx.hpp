#pragma once

#include <cstdint>

constexpr int ERS_TX_PIN = 5;
constexpr int ERS_HALF_BIT_US = 825;
constexpr int ERS_FRAME_INTERVAL_US = 250000;
constexpr uint8_t ERS_BOILER_ID_HIGH = 0x75;
constexpr uint8_t ERS_BOILER_ID_LOW = 0x9F;

struct ERSFrame {
    uint8_t data[16];
};

class ERSTransmitter {
public:
    ERSTransmitter();
    ~ERSTransmitter();

    bool begin();
    void close();
    void send_group(int mode, int setpoint, int battery);
    bool send_frame(const ERSFrame &frame);

    static bool build_frame(int frame_index, int mode, int setpoint,
                            int battery, ERSFrame *out);

private:
    bool rmt_ready_ = false;
    void *rmt_chan_ = nullptr;
    void *rmt_encoder_ = nullptr;
    int pin_ = ERS_TX_PIN;

    bool send_frame_rmt(const ERSFrame &frame);
    void send_frame_soft(const ERSFrame &frame);
    static int build_durations(const ERSFrame &frame, uint16_t *out, int max_out);
    void write_bit_soft(int bit, int state, int *bitstuff_count);
};
