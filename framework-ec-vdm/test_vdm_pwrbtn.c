#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define BIT(n) (1U << (n))
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define EC_SUCCESS 0
#define PD_ROLE_UFP 0
#define PD_ROLE_DFP 1
#define CCG_PD_STATUS_REG(p) (0x1008 + ((p) * 0x1000))
#define CONFIG_FRAMEWORK_DOCK_VDM_PWRBTN 1
#define CONFIG_FRAMEWORK_DOCK_VDM_SVID 0x32AC
#define CONFIG_FRAMEWORK_DOCK_VDM_ALLOW_UFP 0
#define CONFIG_FRAMEWORK_DOCK_VDM_VENDOR_DELL 1
#define IS_ENABLED(x) (x)
#define CPRINTS(fmt, ...) do { } while (0)

struct pd_port_state { int data_role; };
static struct pd_port_state pd_port_states[4];
static bool alert_press;
static uint8_t mock_pd_status_byte0 = BIT(6);
static int last_sim_duration = -1;
static int sim_call_count = 0;

static int cypd_read_reg_block(int controller, int reg, uint8_t *buf, int len)
{
	(void)controller; (void)reg;
	memset(buf, 0, (size_t)len);
	buf[0] = mock_pd_status_byte0;
	return EC_SUCCESS;
}

static void power_button_simulate_press(unsigned int duration)
{
	last_sim_duration = (int)duration;
	sim_call_count++;
}

#define VDM_HDR_SVID(hdr)		(((hdr) >> 16) & 0xFFFF)
#define VDM_HDR_IS_STRUCTURED(hdr)	(((hdr) & BIT(15)) != 0)
#define VDM_HDR_CMD_BITS(hdr)		((hdr) & 0x7FFF)
#define VDM_PWRBTN_CMD_PRESS		0x0001
#define VDM_PWRBTN_CMD_RELEASE		0x0002
#define VDM_PWRBTN_CMD_PULSE		0x0003
#define VDM_PWRBTN_PULSE_MS		200
#define VDM_SVID_DELL			0x413C

enum dock_vdm_action { DOCK_VDM_ACT_NONE = 0, DOCK_VDM_ACT_PRESS, DOCK_VDM_ACT_RELEASE, DOCK_VDM_ACT_PULSE };
struct dock_vdm_rule {
	const char *name;
	uint16_t svid;
	bool structured;
	uint16_t hdr_mask;
	uint16_t hdr_val;
	bool match_vdo0;
	uint32_t vdo0_mask;
	uint32_t vdo0_val;
	enum dock_vdm_action action;
};

static const struct dock_vdm_rule static_dock_vdm_rules[] = {
	{ "custom-press", CONFIG_FRAMEWORK_DOCK_VDM_SVID, false, 0x7FFF, VDM_PWRBTN_CMD_PRESS, false, 0, 0, DOCK_VDM_ACT_PRESS },
	{ "custom-release", CONFIG_FRAMEWORK_DOCK_VDM_SVID, false, 0x7FFF, VDM_PWRBTN_CMD_RELEASE, false, 0, 0, DOCK_VDM_ACT_RELEASE },
	{ "custom-pulse", CONFIG_FRAMEWORK_DOCK_VDM_SVID, false, 0x7FFF, VDM_PWRBTN_CMD_PULSE, false, 0, 0, DOCK_VDM_ACT_PULSE },
	{ "dell-attention", VDM_SVID_DELL, true, 0x001F, 0x0006, true, 0xFFFFFFFF, 0x00000001, DOCK_VDM_ACT_PULSE },
};

static struct dock_vdm_rule dynamic_dock_vdm_rule;
static bool vdm_dump_enabled;

static uint32_t read_le32(const uint8_t *p)
{
	return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static bool dock_vdm_rule_matches(const struct dock_vdm_rule *r, uint32_t vdm_hdr, const uint8_t *data, int len)
{
	if (r->action == DOCK_VDM_ACT_NONE) return false;
	if (VDM_HDR_IS_STRUCTURED(vdm_hdr) != r->structured) return false;
	if (VDM_HDR_SVID(vdm_hdr) != r->svid) return false;
	if ((VDM_HDR_CMD_BITS(vdm_hdr) & r->hdr_mask) != r->hdr_val) return false;
	if (r->match_vdo0) {
		if (len < 12) return false;
		if ((read_le32(&data[8]) & r->vdo0_mask) != r->vdo0_val) return false;
	}
	return true;
}

static bool cypd_handle_dock_vdm_pwrbtn(int controller, int port, const uint8_t *data, int len)
{
	int port_idx = (controller << 1) + port;
	uint8_t pd_status_reg[4];
	uint32_t vdm_hdr;
	const struct dock_vdm_rule *matched = NULL;
	size_t i;

	if (len < 8 || data[2] != 0) return false;
	vdm_hdr = read_le32(&data[4]);
	(void)vdm_dump_enabled;

	if (dock_vdm_rule_matches(&dynamic_dock_vdm_rule, vdm_hdr, data, len)) {
		matched = &dynamic_dock_vdm_rule;
	} else {
		for (i = 0; i < ARRAY_SIZE(static_dock_vdm_rules); i++) {
			if (dock_vdm_rule_matches(&static_dock_vdm_rules[i], vdm_hdr, data, len)) {
				matched = &static_dock_vdm_rules[i];
				break;
			}
		}
	}
	if (!matched) return false;

	if (cypd_read_reg_block(controller, CCG_PD_STATUS_REG(port), pd_status_reg, 4) == EC_SUCCESS)
		pd_port_states[port_idx].data_role = (pd_status_reg[0] & BIT(6)) ? PD_ROLE_DFP : PD_ROLE_UFP;

	if (!IS_ENABLED(CONFIG_FRAMEWORK_DOCK_VDM_ALLOW_UFP) && pd_port_states[port_idx].data_role != PD_ROLE_DFP)
		return true;

	if (matched->action == DOCK_VDM_ACT_PRESS) { power_button_simulate_press(13000); alert_press = true; }
	else if (matched->action == DOCK_VDM_ACT_RELEASE) { power_button_simulate_press(1); alert_press = false; }
	else if (matched->action == DOCK_VDM_ACT_PULSE) { power_button_simulate_press(200); alert_press = false; }
	return true;
}

static void make_pkt(uint8_t out[12], uint8_t sop, uint32_t vdm_hdr, uint32_t vdo0)
{
	out[0] = 0x8f; out[1] = 0x20; out[2] = sop; out[3] = 0x00;
	for (int i = 0; i < 4; i++) out[4 + i] = (uint8_t)((vdm_hdr >> (8 * i)) & 0xFF);
	for (int i = 0; i < 4; i++) out[8 + i] = (uint8_t)((vdo0 >> (8 * i)) & 0xFF);
}

int main(void)
{
	uint8_t pkt[12];

	/* 1-3: Custom SVID 0x32AC UVDM press/release/pulse */
	make_pkt(pkt, 0, (0x32ACU << 16) | 1U, 0);
	assert(cypd_handle_dock_vdm_pwrbtn(0, 1, pkt, 8) && last_sim_duration == 13000 && alert_press);
	make_pkt(pkt, 0, (0x32ACU << 16) | 2U, 0);
	assert(cypd_handle_dock_vdm_pwrbtn(0, 1, pkt, 8) && last_sim_duration == 1 && !alert_press);
	make_pkt(pkt, 0, (0x32ACU << 16) | 3U, 0);
	assert(cypd_handle_dock_vdm_pwrbtn(1, 0, pkt, 8) && last_sim_duration == 200);

	/* 4: Dell Structured VDM Attention with matching VDO0 */
	make_pkt(pkt, 0, (0x413CU << 16) | BIT(15) | 0x0006U, 0x00000001U);
	assert(cypd_handle_dock_vdm_pwrbtn(0, 0, pkt, 12) && sim_call_count == 4 && last_sim_duration == 200);

	/* 5: Dell Structured VDM with non-matching VDO0 passes through */
	make_pkt(pkt, 0, (0x413CU << 16) | BIT(15) | 0x0006U, 0x00000099U);
	assert(!cypd_handle_dock_vdm_pwrbtn(0, 0, pkt, 12) && sim_call_count == 4);

	/* 6: Runtime dynamic rule (e.g. HP SVID 0x03F0 UVDM) */
	dynamic_dock_vdm_rule = (struct dock_vdm_rule){
		"dyn", 0x03F0, false, 0x00FF, 0x0042, true, 0xFF, 0x0A, DOCK_VDM_ACT_PRESS
	};
	make_pkt(pkt, 0, (0x03F0U << 16) | 0x0042U, 0x1234560AU);
	assert(cypd_handle_dock_vdm_pwrbtn(0, 0, pkt, 12) && sim_call_count == 5 && last_sim_duration == 13000);

	/* 7: UFP role blocked */
	mock_pd_status_byte0 = 0x00;
	assert(cypd_handle_dock_vdm_pwrbtn(0, 0, pkt, 12) && sim_call_count == 5);

	printf("ALL 7 TABLE-DRIVEN + VENDOR + DYNAMIC VDM TESTS PASSED!\n");
	return 0;
}
