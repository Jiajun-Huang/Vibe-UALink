# Register space (ualink_accel)

<!-- Generated file, do not edit. Source: spec/yaml/csr.yaml, generator: spec/scripts/gen_csr.py -->

APB3 slave with 32-bit registers at byte addresses (12-bit `paddr`), no wait states; an unmapped address answers `pslverr`. Port and PL fields are 4 wide whatever `NUM_PORTS` is (unused ones read 0). Access: rw stored, wo stored write-only (reads 0: secrets), wp write-1 pulse (reads 0), ro status, w1c sticky / write 1 to clear, cnt saturating counter (cleared by CTRL.cnt_clr), const.

| Address | Register | Bits | Field | Access | Reset | Description |
|---|---|---|---|---|---|---|
| 0x000 | ID | 31:0 | id | const | 0x55ac0200 | Identification |
| 0x004 | CFG | 9:0 | cfg_dev_id | rw | 0 | Configuration. Physical Accelerator ID of this station |
|  |  | 16 | cfg_rs_ram_en | rw | 1 | RS: RAMs after PwrDn (DL/PL 3.3.7) |
|  |  | 17 | cfg_recover_en | rw | 1 | DL: after a Folding Recovery, DL Idle -> DL NOP without firmware (2.7.1.2) |
|  |  | 18 | ras_en | rw | 1 | RAS: errors enter TL Drop Mode; 0: they are only logged. A port whose link went down drops its own traffic either way, until its link is back (ras_notes A11) |
|  |  | 19 | ras_data_as_ctl | rw | 0 | RAS: treat UPLI Data Errors as Control Errors (CS 3.1.4.1) |
| 0x008 | CTRL | 3:0 | dl_fw_enable | wp | 0 | Control pulses. per port: DL Idle -> DL NOP (firmware enable) |
|  |  | 7:4 | dl_err_inject | wp | 0 | per port: error containment test (uerr) |
|  |  | 11:8 | lw_req | wp | 0 | per port: Link Width change request to LW_CFG target |
|  |  | 15:12 | lw_lock_clr | wp | 0 | per port: clear the Link Width lockout |
|  |  | 16 | ras_clr | wp | 0 | leave Drop Mode, clear the RAS log |
|  |  | 17 | fec_cnt_clr | wp | 0 | clear the FEC counters |
|  |  | 18 | cnt_clr | wp | 0 | clear the DL event counters |
| 0x00C | LW_CFG | 15:0 | lw_tgt | rw | 0 | Link Width negotiation (Link Folding). 4 bits per port: target PL mask |
|  |  | 19:16 | lw_prio | rw | 0 | per port: priority requester |
| 0x010 | IRQ_EN | 8:0 | irq_en | rw | 0 | Interrupt enables (irq = any enabled IRQ_STATUS bit) |
| 0x014 | IRQ_STATUS | 8:0 | irq_status | w1c | 0 | Interrupt status. [0] RAS error (first error logged), [1] UPLI parity error, [5:2] link up changed per port, [6] UALinkSec auth fail, [7] TL error, [8] RS/resiliency error; [6] is set by every auth fail; [8:7] by each error bit that rises in TL_ERR, PL_Q (rs_err) or LINK (res_err): those bits are sticky until reset (TL_ERR: until the port's next link reset), so a repeat of an error already shown there does not interrupt again |
| 0x018 | UPLI_ERR | 7:0 | upli_err | ro |  | UPLI interface checks (sticky). [1:0] inbound credit / buffer, [4:2] TDM, [6:5] outbound credit |
| 0x040 | LINK_P0 | 1:0 | link_state0 | ro |  | Link status of port 0. 0 Down, 1 Idle, 2 NOP, 3 Up |
|  |  | 2 | link_up0 | ro |  | `link_up[0]` |
|  |  | 3 | peer_init0 | ro |  | `tl_peer_init_done[0]` |
|  |  | 4 | lw_busy0 | ro |  | `lw_busy[0]` |
|  |  | 5 | lw_lock0 | ro |  | `lw_lock[0]` |
|  |  | 6 | lw_nack0 | w1c | 0 | sticky Link Width NACK (write 1 to clear) |
|  |  | 11:8 | lw_cur0 | ro |  | current PL mask |
|  |  | 14:12 | sub_a0 | ro |  | `dl_sub_state[0][0]` |
|  |  | 18:16 | sub_b0 | ro |  | `dl_sub_state[0][1]` |
|  |  | 23:20 | res_err0 | ro |  | `dl_res_err[0]` |
| 0x044 | LINK_P1 | 1:0 | link_state1 | ro |  | Link status of port 1. 0 Down, 1 Idle, 2 NOP, 3 Up |
|  |  | 2 | link_up1 | ro |  | `link_up[1]` |
|  |  | 3 | peer_init1 | ro |  | `tl_peer_init_done[1]` |
|  |  | 4 | lw_busy1 | ro |  | `lw_busy[1]` |
|  |  | 5 | lw_lock1 | ro |  | `lw_lock[1]` |
|  |  | 6 | lw_nack1 | w1c | 0 | sticky Link Width NACK (write 1 to clear) |
|  |  | 11:8 | lw_cur1 | ro |  | current PL mask |
|  |  | 14:12 | sub_a1 | ro |  | `dl_sub_state[1][0]` |
|  |  | 18:16 | sub_b1 | ro |  | `dl_sub_state[1][1]` |
|  |  | 23:20 | res_err1 | ro |  | `dl_res_err[1]` |
| 0x048 | LINK_P2 | 1:0 | link_state2 | ro |  | Link status of port 2. 0 Down, 1 Idle, 2 NOP, 3 Up |
|  |  | 2 | link_up2 | ro |  | `link_up[2]` |
|  |  | 3 | peer_init2 | ro |  | `tl_peer_init_done[2]` |
|  |  | 4 | lw_busy2 | ro |  | `lw_busy[2]` |
|  |  | 5 | lw_lock2 | ro |  | `lw_lock[2]` |
|  |  | 6 | lw_nack2 | w1c | 0 | sticky Link Width NACK (write 1 to clear) |
|  |  | 11:8 | lw_cur2 | ro |  | current PL mask |
|  |  | 14:12 | sub_a2 | ro |  | `dl_sub_state[2][0]` |
|  |  | 18:16 | sub_b2 | ro |  | `dl_sub_state[2][1]` |
|  |  | 23:20 | res_err2 | ro |  | `dl_res_err[2]` |
| 0x04C | LINK_P3 | 1:0 | link_state3 | ro |  | Link status of port 3. 0 Down, 1 Idle, 2 NOP, 3 Up |
|  |  | 2 | link_up3 | ro |  | `link_up[3]` |
|  |  | 3 | peer_init3 | ro |  | `tl_peer_init_done[3]` |
|  |  | 4 | lw_busy3 | ro |  | `lw_busy[3]` |
|  |  | 5 | lw_lock3 | ro |  | `lw_lock[3]` |
|  |  | 6 | lw_nack3 | w1c | 0 | sticky Link Width NACK (write 1 to clear) |
|  |  | 11:8 | lw_cur3 | ro |  | current PL mask |
|  |  | 14:12 | sub_a3 | ro |  | `dl_sub_state[3][0]` |
|  |  | 18:16 | sub_b3 | ro |  | `dl_sub_state[3][1]` |
|  |  | 23:20 | res_err3 | ro |  | `dl_res_err[3]` |
| 0x060 | TL_ERR_P0 | 9:0 | tl_err0 | ro |  | TL errors of port 0 (sticky). `tl_err[0]` |
| 0x064 | TL_ERR_P1 | 9:0 | tl_err1 | ro |  | TL errors of port 1 (sticky). `tl_err[1]` |
| 0x068 | TL_ERR_P2 | 9:0 | tl_err2 | ro |  | TL errors of port 2 (sticky). `tl_err[2]` |
| 0x06C | TL_ERR_P3 | 9:0 | tl_err3 | ro |  | TL errors of port 3 (sticky). `tl_err[3]` |
| 0x080 | PL_Q0 | 1:0 | rs_link_fault0 | ro |  | Physical layer status of PL 0. 0 OK, 1 Local, 2 Remote Fault |
|  |  | 3:2 | rs_err0 | ro |  | `rs_err[0]` |
|  |  | 4 | pl_off0 | ro |  | PMD in low power (folded) |
|  |  | 5 | tx_uerr0 | ro |  | `tx_uerr[0]` |
|  |  | 6 | pcs_lock0 | ro |  | PCS alignment lock |
| 0x084 | PL_Q1 | 1:0 | rs_link_fault1 | ro |  | Physical layer status of PL 1. 0 OK, 1 Local, 2 Remote Fault |
|  |  | 3:2 | rs_err1 | ro |  | `rs_err[1]` |
|  |  | 4 | pl_off1 | ro |  | PMD in low power (folded) |
|  |  | 5 | tx_uerr1 | ro |  | `tx_uerr[1]` |
|  |  | 6 | pcs_lock1 | ro |  | PCS alignment lock |
| 0x088 | PL_Q2 | 1:0 | rs_link_fault2 | ro |  | Physical layer status of PL 2. 0 OK, 1 Local, 2 Remote Fault |
|  |  | 3:2 | rs_err2 | ro |  | `rs_err[2]` |
|  |  | 4 | pl_off2 | ro |  | PMD in low power (folded) |
|  |  | 5 | tx_uerr2 | ro |  | `tx_uerr[2]` |
|  |  | 6 | pcs_lock2 | ro |  | PCS alignment lock |
| 0x08C | PL_Q3 | 1:0 | rs_link_fault3 | ro |  | Physical layer status of PL 3. 0 OK, 1 Local, 2 Remote Fault |
|  |  | 3:2 | rs_err3 | ro |  | `rs_err[3]` |
|  |  | 4 | pl_off3 | ro |  | PMD in low power (folded) |
|  |  | 5 | tx_uerr3 | ro |  | `tx_uerr[3]` |
|  |  | 6 | pcs_lock3 | ro |  | PCS alignment lock |
| 0x100 | FEC_CORR_Q0 | 31:0 | fec_corr_cw0 | ro |  | Corrected codewords on PL 0. `fec_corr_cw[0]` |
| 0x104 | FEC_UNCORR_Q0 | 31:0 | fec_uncorr_cw0 | ro |  | Uncorrectable codewords on PL 0. `fec_uncorr_cw[0]` |
| 0x108 | FEC_SYM_Q0 | 31:0 | fec_corr_sym0 | ro |  | Corrected symbols on PL 0. `fec_corr_sym[0]` |
| 0x110 | FEC_CORR_Q1 | 31:0 | fec_corr_cw1 | ro |  | Corrected codewords on PL 1. `fec_corr_cw[1]` |
| 0x114 | FEC_UNCORR_Q1 | 31:0 | fec_uncorr_cw1 | ro |  | Uncorrectable codewords on PL 1. `fec_uncorr_cw[1]` |
| 0x118 | FEC_SYM_Q1 | 31:0 | fec_corr_sym1 | ro |  | Corrected symbols on PL 1. `fec_corr_sym[1]` |
| 0x120 | FEC_CORR_Q2 | 31:0 | fec_corr_cw2 | ro |  | Corrected codewords on PL 2. `fec_corr_cw[2]` |
| 0x124 | FEC_UNCORR_Q2 | 31:0 | fec_uncorr_cw2 | ro |  | Uncorrectable codewords on PL 2. `fec_uncorr_cw[2]` |
| 0x128 | FEC_SYM_Q2 | 31:0 | fec_corr_sym2 | ro |  | Corrected symbols on PL 2. `fec_corr_sym[2]` |
| 0x130 | FEC_CORR_Q3 | 31:0 | fec_corr_cw3 | ro |  | Corrected codewords on PL 3. `fec_corr_cw[3]` |
| 0x134 | FEC_UNCORR_Q3 | 31:0 | fec_uncorr_cw3 | ro |  | Uncorrectable codewords on PL 3. `fec_uncorr_cw[3]` |
| 0x138 | FEC_SYM_Q3 | 31:0 | fec_corr_sym3 | ro |  | Corrected symbols on PL 3. `fec_corr_sym[3]` |
| 0x200 | DLEV0_P0 | 15:0 | ev_bad_rx0 | cnt | 0 | DL event counters of port 0. `dl_ev[0][0]` |
|  |  | 31:16 | ev_replay0 | cnt | 0 | `dl_ev[0][1]` |
| 0x204 | DLEV1_P0 | 15:0 | ev_replay_req0 | cnt | 0 | DL event counters of port 0. `dl_ev[0][2]` |
|  |  | 31:16 | ev_llr_err0 | cnt | 0 | `dl_ev[0][3]` |
| 0x208 | DLEV2_P0 | 15:0 | ev_unpack_err0 | cnt | 0 | DL event counters of port 0. `dl_ev[0][4]` |
|  |  | 31:16 | ev_msg_err0 | cnt | 0 | `dl_ev[0][5]` |
| 0x20C | DLEV3_P0 | 15:0 | ev_frame_err0 | cnt | 0 | DL event counters of port 0. `dl_ev[0][6]` |
|  |  | 31:16 | ev_unpack_ovf0 | cnt | 0 | `dl_ev[0][7]` |
| 0x210 | DLEV0_P1 | 15:0 | ev_bad_rx1 | cnt | 0 | DL event counters of port 1. `dl_ev[1][0]` |
|  |  | 31:16 | ev_replay1 | cnt | 0 | `dl_ev[1][1]` |
| 0x214 | DLEV1_P1 | 15:0 | ev_replay_req1 | cnt | 0 | DL event counters of port 1. `dl_ev[1][2]` |
|  |  | 31:16 | ev_llr_err1 | cnt | 0 | `dl_ev[1][3]` |
| 0x218 | DLEV2_P1 | 15:0 | ev_unpack_err1 | cnt | 0 | DL event counters of port 1. `dl_ev[1][4]` |
|  |  | 31:16 | ev_msg_err1 | cnt | 0 | `dl_ev[1][5]` |
| 0x21C | DLEV3_P1 | 15:0 | ev_frame_err1 | cnt | 0 | DL event counters of port 1. `dl_ev[1][6]` |
|  |  | 31:16 | ev_unpack_ovf1 | cnt | 0 | `dl_ev[1][7]` |
| 0x220 | DLEV0_P2 | 15:0 | ev_bad_rx2 | cnt | 0 | DL event counters of port 2. `dl_ev[2][0]` |
|  |  | 31:16 | ev_replay2 | cnt | 0 | `dl_ev[2][1]` |
| 0x224 | DLEV1_P2 | 15:0 | ev_replay_req2 | cnt | 0 | DL event counters of port 2. `dl_ev[2][2]` |
|  |  | 31:16 | ev_llr_err2 | cnt | 0 | `dl_ev[2][3]` |
| 0x228 | DLEV2_P2 | 15:0 | ev_unpack_err2 | cnt | 0 | DL event counters of port 2. `dl_ev[2][4]` |
|  |  | 31:16 | ev_msg_err2 | cnt | 0 | `dl_ev[2][5]` |
| 0x22C | DLEV3_P2 | 15:0 | ev_frame_err2 | cnt | 0 | DL event counters of port 2. `dl_ev[2][6]` |
|  |  | 31:16 | ev_unpack_ovf2 | cnt | 0 | `dl_ev[2][7]` |
| 0x230 | DLEV0_P3 | 15:0 | ev_bad_rx3 | cnt | 0 | DL event counters of port 3. `dl_ev[3][0]` |
|  |  | 31:16 | ev_replay3 | cnt | 0 | `dl_ev[3][1]` |
| 0x234 | DLEV1_P3 | 15:0 | ev_replay_req3 | cnt | 0 | DL event counters of port 3. `dl_ev[3][2]` |
|  |  | 31:16 | ev_llr_err3 | cnt | 0 | `dl_ev[3][3]` |
| 0x238 | DLEV2_P3 | 15:0 | ev_unpack_err3 | cnt | 0 | DL event counters of port 3. `dl_ev[3][4]` |
|  |  | 31:16 | ev_msg_err3 | cnt | 0 | `dl_ev[3][5]` |
| 0x23C | DLEV3_P3 | 15:0 | ev_frame_err3 | cnt | 0 | DL event counters of port 3. `dl_ev[3][6]` |
|  |  | 31:16 | ev_unpack_ovf3 | cnt | 0 | `dl_ev[3][7]` |
| 0x300 | RAS_STATUS | 3:0 | ras_drop | ro |  | RAS state and log (CS 3.1), cleared by CTRL.ras_clr. TL Drop Mode per port |
|  |  | 7:4 | ras_link_down | ro |  | Link Down error per port |
|  |  | 11:8 | ras_iso_sent | ro |  | ISOLATE delivered per port |
|  |  | 12 | ras_ctl_err | ro |  | UPLI Control Error or TL Rx error |
|  |  | 13 | ras_poison | ro |  | UPLI Data Error (poisoned) |
|  |  | 16 | ras_first_vld | ro |  | `ras_stat.first_vld` |
|  |  | 17 | ras_first_type | ro |  | 0 Link Down, 1 Control Error |
|  |  | 19:18 | ras_first_port | ro |  | `ras_stat.first_port` |
| 0x304 | RAS_DROP_CNT | 31:0 | ras_drop_cnt | ro |  | Beats dropped in TL Drop Mode. `ras_stat.drop_cnt` |
| 0x308 | RAS_POISON_CNT | 31:0 | ras_poison_cnt | ro |  | Beats poisoned for UPLI Data Errors. `ras_stat.poison_cnt` |
| 0x30C | PAR_ERR | 21:0 | par_err_log | w1c | 0 | UPLI parity errors found (CS 3.1.1), per check. control: [0] ReqVld [1] Req [2] ReqAddr [3] OrigDataVld [4] OrigDataFields [5] RdRspVld [6] RdRsp [7] WrRspVld [8] WrRsp, [12:9] CreditVld of ReqCredit OrigDataCredit RdRspCredit WrRspCredit, [16:13] their Credit fields; data: [17] OrigData / ByteEn [18] RdRspData; auth tag control: [19] ReqAuthTag [20] RdRspAuthTag [21] WrRspAuthTag |
| 0x400 | SEC_CTRL | 0 | sec_en | rw | 0 | UALinkSec control. Program the keys, peers and modes with sec_en = 0, then set sec_en and pulse sec_start. After a Link Down install new master keys first (sec_notes S17). UALinkSec on (all ports); 0 resets the engines |
|  |  | 1 | sec_enc | rw | 1 | encryption |
|  |  | 2 | sec_auth | rw | 1 | authentication |
|  |  | 3 | sec_pcrc | rw | 0 | PCRC (8.5.13), with authentication |
|  |  | 4 | sec_inc_en | rw | 0 | protect collective traffic on the link to the switch with the INC keys (CS 8.6); 0: collectives go in clear |
|  |  | 8 | sec_start | wp | 0 | derive the initial keys from master keys 0 (8.5.8, 8.6.6) |
|  |  | 9 | sec_swap | wp | 0 | SW key swap (8.5.7.4.2): every pair, the switch link included, moves to the other master key |
| 0x404 | SEC_THRESHOLD | 31:0 | sec_threshold | rw | 4294967295 | Transactions per derived key before a KeyDerive flow (8.5.7.4) |
| 0x408 | SEC_PEER0 | 9:0 | sec_peer_id0 | rw | 0 | UALinkSec peer accelerator 0 (security resource 0 of every port). its accelerator ID |
|  |  | 25:16 | sec_peer_port0 | rw | 0 | its port number linked to our port 0 (port p: + p) |
|  |  | 31 | sec_peer_en0 | rw | 0 | resource in use |
| 0x40C | SEC_PEER1 | 9:0 | sec_peer_id1 | rw | 0 | UALinkSec peer accelerator 1 (security resource 1 of every port). its accelerator ID |
|  |  | 25:16 | sec_peer_port1 | rw | 0 | its port number linked to our port 0 (port p: + p) |
|  |  | 31 | sec_peer_en1 | rw | 0 | resource in use |
| 0x410 | SEC_STATUS | 3:0 | sec_ready | ro |  | UALinkSec status. per port: keys derived |
|  |  | 11:4 | sec_failed | ro |  | per port, 2 bits (per peer): source stopped after an integrity failure (8.5.11) |
|  |  | 19:12 | sec_err | ro |  | per port, 2 bits: [0] unknown peer, [1] reserved tag used by the accelerator |
|  |  | 23:20 | sec_swap_active | ro |  | per port: key swap in progress (delay window or pending completion) |
|  |  | 27:24 | sec_swap_to | ro |  | per port: sticky key swap completion timeout (CS 8.5.7.4.2) |
| 0x414 | SEC_SWAPS | 15:0 | sec_swaps0 | ro |  | Key swaps completed (ports 0-1). port 0 |
|  |  | 31:16 | sec_swaps1 | ro |  | port 1 |
| 0x418 | SEC_SWAPS2 | 15:0 | sec_swaps2 | ro |  | Key swaps completed (ports 2-3). port 2 |
|  |  | 31:16 | sec_swaps3 | ro |  | port 3 |
| 0x41C | SEC_SWAP_DELAY | 15:0 | sec_swap_delay | rw | 0 | UALinkSec key swap window delay and completion timeout in cycles (CS 8.5.7.4.2; 0 = immediate / disabled) |
|  |  | 31:16 | sec_swap_timeout | rw | 0 | key swap completion timeout in cycles (CS 8.5.7.4.2; 0 = disabled) |
| 0x420 | SEC_CNT_P0 | 15:0 | sec_rolls0 | ro |  | UALinkSec counters of port 0. KeyDerive flows started |
|  |  | 31:16 | sec_auth_fail0 | ro |  | integrity failures |
| 0x424 | SEC_CNT_P1 | 15:0 | sec_rolls1 | ro |  | UALinkSec counters of port 1. KeyDerive flows started |
|  |  | 31:16 | sec_auth_fail1 | ro |  | integrity failures |
| 0x428 | SEC_CNT_P2 | 15:0 | sec_rolls2 | ro |  | UALinkSec counters of port 2. KeyDerive flows started |
|  |  | 31:16 | sec_auth_fail2 | ro |  | integrity failures |
| 0x42C | SEC_CNT_P3 | 15:0 | sec_rolls3 | ro |  | UALinkSec counters of port 3. KeyDerive flows started |
|  |  | 31:16 | sec_auth_fail3 | ro |  | integrity failures |
| 0x440 | SEC_MK0 | 31:0 | sec_mk0 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x444 | SEC_MK1 | 31:0 | sec_mk1 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x448 | SEC_MK2 | 31:0 | sec_mk2 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x44C | SEC_MK3 | 31:0 | sec_mk3 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x450 | SEC_MK4 | 31:0 | sec_mk4 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x454 | SEC_MK5 | 31:0 | sec_mk5 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x458 | SEC_MK6 | 31:0 | sec_mk6 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x45C | SEC_MK7 | 31:0 | sec_mk7 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x460 | SEC_MK8 | 31:0 | sec_mk8 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x464 | SEC_MK9 | 31:0 | sec_mk9 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x468 | SEC_MK10 | 31:0 | sec_mk10 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x46C | SEC_MK11 | 31:0 | sec_mk11 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x470 | SEC_MK12 | 31:0 | sec_mk12 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x474 | SEC_MK13 | 31:0 | sec_mk13 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x478 | SEC_MK14 | 31:0 | sec_mk14 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x47C | SEC_MK15 | 31:0 | sec_mk15 | wo | 0 | Master keys, write-only: SEC_MK0-7 key 0, SEC_MK8-15 key 1; word w of a key is its bits [32w+31:32w] (key byte 0 in word 7 bits 31:24) |
| 0x480 | SEC_INC_PEER | 9:0 | sec_inc_id | rw | 0 | The switch at the other end of the links (CS 8.6.1.3). its Switch ID |
|  |  | 25:16 | sec_inc_port | rw | 0 | its port number linked to our port 0 (port p: + p) |
| 0x484 | SEC_INC_STATUS | 3:0 | sec_inc_failed | ro |  | INC security status (CS 8.6.7, 8.7). per port: integrity failure on collective traffic, the switch is isolated |
|  |  | 7:4 | sec_inc_err | ro |  | per port: sticky, a KeyRoll for an INC switch reached this port and was dropped |
| 0x4C0 | SEC_INC_MK0 | 31:0 | sec_inc_mk0 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4C4 | SEC_INC_MK1 | 31:0 | sec_inc_mk1 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4C8 | SEC_INC_MK2 | 31:0 | sec_inc_mk2 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4CC | SEC_INC_MK3 | 31:0 | sec_inc_mk3 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4D0 | SEC_INC_MK4 | 31:0 | sec_inc_mk4 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4D4 | SEC_INC_MK5 | 31:0 | sec_inc_mk5 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4D8 | SEC_INC_MK6 | 31:0 | sec_inc_mk6 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4DC | SEC_INC_MK7 | 31:0 | sec_inc_mk7 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4E0 | SEC_INC_MK8 | 31:0 | sec_inc_mk8 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4E4 | SEC_INC_MK9 | 31:0 | sec_inc_mk9 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4E8 | SEC_INC_MK10 | 31:0 | sec_inc_mk10 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4EC | SEC_INC_MK11 | 31:0 | sec_inc_mk11 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4F0 | SEC_INC_MK12 | 31:0 | sec_inc_mk12 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4F4 | SEC_INC_MK13 | 31:0 | sec_inc_mk13 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4F8 | SEC_INC_MK14 | 31:0 | sec_inc_mk14 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
| 0x4FC | SEC_INC_MK15 | 31:0 | sec_inc_mk15 | wo | 0 | INC master keys (CS 8.6.4), write-only, laid out as SEC_MK; they must differ from SEC_MK |
