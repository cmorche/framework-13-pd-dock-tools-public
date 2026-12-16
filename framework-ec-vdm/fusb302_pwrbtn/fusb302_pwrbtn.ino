/*
 * fusb302_pwrbtn.ino — External USB-C PD Power Button for Framework Laptop 13
 * Targets: ESP32-S3 or Raspberry Pi Pico (RP2040) + FUSB302B I2C breakout
 *
 * Supports TWO wire protocols (selectable at compile time):
 *   1. MODE_PD31_ALERT (Default — works on STOCK UNMODIFIED Framework 13 EC!):
 *      Sends USB-PD 3.1 Extended Alert (PD_DATA_ALERT = 0x06):
 *        Press   -> ADO = 0x80000002 (ADO_EXTENDED_ALERT_EVENT | ADO_POWER_BUTTON_PRESS)
 *        Release -> ADO = 0x80000003 (ADO_EXTENDED_ALERT_EVENT | ADO_POWER_BUTTON_RELEASE)
 *   2. MODE_CUSTOM_VDM (Works with our patched Framework EC cypd_handle_dock_vdm_pwrbtn):
 *      Sends SOP Unstructured VDM (PD_DATA_VENDOR_DEF = 0x0F):
 *        Press   -> VDM Header = (SVID << 16) | 0x0001
 *        Release -> VDM Header = (SVID << 16) | 0x0002
 *
 * Non-blocking millis() state machine; 3.3V logic only.
 */

#include <Arduino.h>
#include <Wire.h>

/* ---------------- User Configuration ---------------- */
#define USE_CUSTOM_VDM_MODE   0       /* 0 = Stock EC PD 3.1 Alert, 1 = Patched EC UVDM */
#define CUSTOM_VDM_SVID       0x32AC  /* Matches CONFIG_FRAMEWORK_DOCK_VDM_SVID */

#if defined(ARDUINO_ARCH_RP2040)
  #define PIN_I2C_SDA         4
  #define PIN_I2C_SCL         5
  #define PIN_FUSB_INT_N      6
  #define PIN_BUTTON          7       /* Active-LOW tactile switch to GND */
#else /* ESP32-S3 default */
  #define PIN_I2C_SDA         8
  #define PIN_I2C_SCL         9
  #define PIN_FUSB_INT_N      10
  #define PIN_BUTTON          0       /* BOOT button or external switch to GND */
#endif

#define DEBOUNCE_MS           30

/* ---------------- FUSB302B Registers ---------------- */
#define FUSB302_ADDR          0x22
#define REG_DEVICE_ID         0x01
#define REG_SWITCHES0         0x02
#define REG_SWITCHES1         0x03
#define REG_MEASURE           0x04
#define REG_CONTROL0          0x06
#define REG_CONTROL1          0x07
#define REG_CONTROL2          0x08
#define REG_CONTROL3          0x09
#define REG_MASK              0x0A
#define REG_POWER             0x0B
#define REG_RESET             0x0C
#define REG_MASKA             0x0E
#define REG_MASKB             0x0F
#define REG_STATUS0A          0x3C
#define REG_STATUS1A          0x3D
#define REG_INTERRUPTA        0x3E
#define REG_INTERRUPTB        0x3F
#define REG_STATUS0           0x40
#define REG_STATUS1           0x41
#define REG_INTERRUPT         0x42
#define REG_FIFOS             0x43

/* FUSB302 TX FIFO Tokens */
#define TOK_TXON              0xA1
#define TOK_SOP1              0x12
#define TOK_SOP2              0x13
#define TOK_SOP3              0x1B
#define TOK_RESET1            0x15
#define TOK_PACKSYM           0x80
#define TOK_JAM_CRC           0xFF
#define TOK_EOP               0x14
#define TOK_TXOFF             0xFE

/* USB-PD 3.0/3.1 Message Types */
#define PD_CTRL_GOOD_CRC      0x01
#define PD_CTRL_ACCEPT        0x03
#define PD_CTRL_PS_RDY        0x06
#define PD_DATA_SRC_CAP       0x01
#define PD_DATA_REQUEST       0x02
#define PD_DATA_ALERT         0x06
#define PD_DATA_VENDOR_DEF    0x0F

#define ADO_PWRBTN_PRESS      0x80000002UL
#define ADO_PWRBTN_RELEASE    0x80000003UL
#define UVDM_PWRBTN_PRESS     (((uint32_t)CUSTOM_VDM_SVID << 16) | 0x0001UL)
#define UVDM_PWRBTN_RELEASE   (((uint32_t)CUSTOM_VDM_SVID << 16) | 0x0002UL)

/* ---------------- Runtime State ---------------- */
static uint8_t tx_msg_id = 0;
static bool pd_contract_ready = false;
static uint8_t active_cc = 0; /* 1 = CC1, 2 = CC2 */

static bool btn_raw_prev = true;
static bool btn_stable = true;
static uint32_t btn_changed_ms = 0;
static uint32_t last_cc_poll_ms = 0;

/* ---------------- Low-Level I2C ---------------- */
static void fusb_write(uint8_t reg, uint8_t val) {
  Wire.beginTransmission(FUSB302_ADDR);
  Wire.write(reg);
  Wire.write(val);
  Wire.endTransmission();
}

static uint8_t fusb_read(uint8_t reg) {
  Wire.beginTransmission(FUSB302_ADDR);
  Wire.write(reg);
  Wire.endTransmission(false);
  Wire.requestFrom((uint8_t)FUSB302_ADDR, (uint8_t)1);
  return Wire.available() ? Wire.read() : 0;
}

static void fusb_flush_tx() { fusb_write(REG_CONTROL0, 0x40); }
static void fusb_flush_rx() { fusb_write(REG_CONTROL1, 0x04); }

/* ---------------- FUSB302 Initialization ---------------- */
static bool fusb_init() {
  fusb_write(REG_RESET, 0x03); /* Full SW + PD reset */
  delay(2);
  uint8_t id = fusb_read(REG_DEVICE_ID);
  if (id == 0x00 || id == 0xFF) return false;

  fusb_write(REG_POWER, 0x0F);     /* Power all blocks */
  fusb_write(REG_CONTROL3, 0x07);  /* Auto-retry x3 */
  fusb_write(REG_MASK, 0x00);      /* Unmask interrupts */
  fusb_write(REG_MASKA, 0x00);
  fusb_write(REG_MASKB, 0x00);
  fusb_write(REG_CONTROL0, 0x00);  /* Unmask global INT_N */
  fusb_write(REG_SWITCHES0, 0x03); /* Enable Rd on CC1 + CC2 (UFP Sink) */
  fusb_flush_tx();
  fusb_flush_rx();
  return true;
}

static uint8_t fusb_detect_cc() {
  /* Measure CC1 */
  fusb_write(REG_SWITCHES0, 0x07); /* Rd1+Rd2 + MEAS_CC1 */
  delayMicroseconds(300);
  uint8_t cc1 = fusb_read(REG_STATUS0) & 0x03;

  /* Measure CC2 */
  fusb_write(REG_SWITCHES0, 0x0B); /* Rd1+Rd2 + MEAS_CC2 */
  delayMicroseconds(300);
  uint8_t cc2 = fusb_read(REG_STATUS0) & 0x03;

  if (cc1 > cc2 && cc1 > 0) {
    fusb_write(REG_SWITCHES0, 0x07); /* Keep MEAS_CC1 + Rd1+Rd2 */
    fusb_write(REG_SWITCHES1, 0x45); /* SPECREV=10 (PD 3.0), AUTO_CRC=1, TXCC1=1 */
    return 1;
  }
  if (cc2 > cc1 && cc2 > 0) {
    fusb_write(REG_SWITCHES0, 0x0B); /* Keep MEAS_CC2 + Rd1+Rd2 */
    fusb_write(REG_SWITCHES1, 0x46); /* SPECREV=10 (PD 3.0), AUTO_CRC=1, TXCC2=1 */
    return 2;
  }
  fusb_write(REG_SWITCHES0, 0x03);
  return 0;
}

/* ---------------- USB-PD Packet TX ---------------- */
static void pd_send_data_msg(uint8_t msg_type, const uint32_t *objects, uint8_t num_obj) {
  /*
   * PD 3.0 Header:
   *   [15]    Extended = 0
   *   [14:12] Num Data Objects
   *   [11:9]  MessageID
   *   [8]     Port Power Role = 0 (Sink)
   *   [7:6]   Spec Revision = 10b (PD 3.0)
   *   [5]     Port Data Role = 0 (UFP)
   *   [4:0]   Message Type
   */
  uint16_t hdr = ((uint16_t)(num_obj & 0x07) << 12) |
                 ((uint16_t)(tx_msg_id & 0x07) << 9) |
                 (0x02U << 6) |
                 (msg_type & 0x1F);
  tx_msg_id = (tx_msg_id + 1) & 0x07;

  uint8_t byte_len = 2 + (num_obj * 4);
  Wire.beginTransmission(FUSB302_ADDR);
  Wire.write(REG_FIFOS);
  Wire.write(TOK_SOP1);
  Wire.write(TOK_SOP1);
  Wire.write(TOK_SOP1);
  Wire.write(TOK_SOP2);
  Wire.write((uint8_t)(TOK_PACKSYM | byte_len));
  Wire.write((uint8_t)(hdr & 0xFF));
  Wire.write((uint8_t)((hdr >> 8) & 0xFF));
  for (uint8_t i = 0; i < num_obj; i++) {
    uint32_t obj = objects[i];
    Wire.write((uint8_t)(obj & 0xFF));
    Wire.write((uint8_t)((obj >> 8) & 0xFF));
    Wire.write((uint8_t)((obj >> 16) & 0xFF));
    Wire.write((uint8_t)((obj >> 24) & 0xFF));
  }
  Wire.write(TOK_JAM_CRC);
  Wire.write(TOK_EOP);
  Wire.write(TOK_TXOFF);
  Wire.write(TOK_TXON);
  Wire.endTransmission();
}

static void pd_send_button_event(bool pressed) {
  if (!pd_contract_ready) {
    Serial.println(F("[PD] Ignored button: PD contract not ready yet"));
    return;
  }
#if USE_CUSTOM_VDM_MODE
  uint32_t vdm_hdr = pressed ? UVDM_PWRBTN_PRESS : UVDM_PWRBTN_RELEASE;
  pd_send_data_msg(PD_DATA_VENDOR_DEF, &vdm_hdr, 1);
  Serial.printf("[PD] Sent UVDM 0x%08lX (%s)\n", (unsigned long)vdm_hdr, pressed ? "PRESS" : "RELEASE");
#else
  uint32_t ado = pressed ? ADO_PWRBTN_PRESS : ADO_PWRBTN_RELEASE;
  pd_send_data_msg(PD_DATA_ALERT, &ado, 1);
  Serial.printf("[PD] Sent PD3.1 Alert ADO 0x%08lX (%s)\n", (unsigned long)ado, pressed ? "PRESS" : "RELEASE");
#endif
}

/* ---------------- USB-PD RX Pump ---------------- */
static void pd_poll_rx() {
  /* Clear latched interrupts */
  (void)fusb_read(REG_INTERRUPT);
  (void)fusb_read(REG_INTERRUPTA);
  (void)fusb_read(REG_INTERRUPTB);

  while ((fusb_read(REG_STATUS1) & 0x20) == 0) { /* While RX_EMPTY == 0 */
    uint8_t tok = fusb_read(REG_FIFOS);
    if ((tok & 0xE0) != 0xE0) {
      fusb_flush_rx();
      break;
    }
    uint8_t h0 = fusb_read(REG_FIFOS);
    uint8_t h1 = fusb_read(REG_FIFOS);
    uint16_t hdr = (uint16_t)h0 | ((uint16_t)h1 << 8);
    uint8_t num_obj = (hdr >> 12) & 0x07;
    uint8_t msg_type = hdr & 0x1F;
    bool extended = (hdr & 0x8000) != 0;

    uint32_t objs[7];
    for (uint8_t i = 0; i < num_obj && i < 7; i++) {
      uint32_t b0 = fusb_read(REG_FIFOS);
      uint32_t b1 = fusb_read(REG_FIFOS);
      uint32_t b2 = fusb_read(REG_FIFOS);
      uint32_t b3 = fusb_read(REG_FIFOS);
      objs[i] = b0 | (b1 << 8) | (b2 << 16) | (b3 << 24);
    }
    /* Discard 4-byte CRC */
    for (uint8_t i = 0; i < 4; i++) (void)fusb_read(REG_FIFOS);

    if (!extended && num_obj > 0 && msg_type == PD_DATA_SRC_CAP) {
      /* Request PDO #1 (5V, 100mA operating / 100mA max) */
      uint32_t rdo = (1UL << 28) | (10UL << 10) | 10UL;
      pd_send_data_msg(PD_DATA_REQUEST, &rdo, 1);
      Serial.println(F("[PD] RX Source_Cap -> TX Request PDO#1 (5V)"));
    } else if (!extended && num_obj == 0 && msg_type == PD_CTRL_PS_RDY) {
      pd_contract_ready = true;
      Serial.println(F("[PD] RX PS_RDY -> Ready for power button events!"));
    }
  }
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_BUTTON, INPUT_PULLUP);
  pinMode(PIN_FUSB_INT_N, INPUT_PULLUP);

#if defined(ARDUINO_ARCH_RP2040)
  Wire.setSDA(PIN_I2C_SDA);
  Wire.setSCL(PIN_I2C_SCL);
  Wire.begin();
#else
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
#endif
  Wire.setClock(400000);

  if (fusb_init()) {
    Serial.println(F("[FUSB302] Initialized OK"));
  } else {
    Serial.println(F("[FUSB302] ERROR: I2C device 0x22 not found"));
  }
}

void loop() {
  uint32_t now = millis();

  /* 1. Poll CC attach/detach every 250ms when idle */
  if (active_cc == 0 && (now - last_cc_poll_ms) >= 250) {
    last_cc_poll_ms = now;
    active_cc = fusb_detect_cc();
    if (active_cc != 0) {
      pd_contract_ready = false;
      tx_msg_id = 0;
      Serial.printf("[FUSB302] Attached on CC%u\n", active_cc);
    }
  }

  /* 2. Pump RX FIFO whenever FUSB302 INT_N is asserted */
  if (active_cc != 0 && digitalRead(PIN_FUSB_INT_N) == LOW) {
    pd_poll_rx();
  }

  /* 3. Non-blocking button debounce */
  bool raw = digitalRead(PIN_BUTTON);
  if (raw != btn_raw_prev) {
    btn_raw_prev = raw;
    btn_changed_ms = now;
  }
  if ((now - btn_changed_ms) >= DEBOUNCE_MS && raw != btn_stable) {
    btn_stable = raw;
    pd_send_button_event(btn_stable == LOW);
  }
}
