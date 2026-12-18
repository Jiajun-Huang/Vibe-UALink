# Register space (ualink_accel)

<!-- Generated file, do not edit. Source: spec/yaml/csr.yaml, generator: spec/scripts/gen_csr.py -->

APB3 slave with 32-bit registers at byte addresses (12-bit `paddr`), no wait states; an unmapped address answers `pslverr`. Port and PL fields are 4 wide whatever `NUM_PORTS` is (unused ones read 0). Access: rw stored, wp write-1 pulse (reads 0), ro status, w1c sticky / write 1 to clear, cnt saturating counter (cleared by CTRL.cnt_clr), const.

| Address | Register | Bits | Field | Access | Reset | Description |
|---|---|---|---|---|---|---|
| 0x000 | ID | 31:0 | id | const | 0x55ac0200 | Identification |
| 0x004 | CFG | 9:0 | cfg_dev_id | rw | 0 | Configuration. Physical Accelerator ID of this station |
|  |  | 16 | cfg_rs_ram_en | rw | 1 | RS: RAMs after PwrDn (DL/PL 3.3.7) |
|  |  | 17 | cfg_recover_en | rw | 1 | DL: Link Resiliency recovery (unfold) allowed |
|  |  | 18 | ras_en | rw | 1 | RAS: errors enter TL Drop Mode |
| 0x008 | CTRL | 3:0 | dl_fw_enable | wp | 0 | Control pulses. per port: DL Idle -> DL NOP (firmware enable) |
|  |  | 7:4 | dl_err_inject | wp | 0 | per port: error containment test (uerr) |
|  |  | 11:8 | lw_req | wp | 0 | per port: Link Width change request to LW_CFG target |
|  |  | 15:12 | lw_lock_clr | wp | 0 | per port: clear the Link Width lockout |
|  |  | 16 | ras_clr | wp | 0 | leave Drop Mode, clear the RAS log |
|  |  | 17 | fec_cnt_clr | wp | 0 | clear the FEC counters |
|  |  | 18 | cnt_clr | wp | 0 | clear the DL event counters |
| 0x00C | LW_CFG | 15:0 | lw_tgt | rw | 0 | Link Width negotiation (Link Folding). 4 bits per port: target PL mask |
|  |  | 19:16 | lw_prio | rw | 0 | per port: priority requester |
| 0x010 | IRQ_EN | 5:0 | irq_en | rw | 0 | Interrupt enables (irq = any enabled IRQ_STATUS bit) |
| 0x014 | IRQ_STATUS | 5:0 | irq_status | w1c | 0 | Interrupt status. [0] RAS error (first error logged), [1] UPLI parity error, [5:2] link up changed per port |
| 0x018 | UPLI_ERR | 7:0 | upli_err | ro |  | UPLI interface checks (sticky). [1:0] inbound credit / buffer, [4:2] TDM, [6:5] outbound credit |
| 0x040 | LINK_P0 | 1:0 | link_state0 | ro |  | Link status of port 0. 0 Down, 1 Idle, 2 NOP, 3 Up |
|  |  | 2 | link_up0 | ro |  | `link_up[0]` |
|  |  | 3 | peer_init0 | ro |  | `tl_peer_init_done[0]` |
|  |  | 4 | lw_busy0 | ro |  | `lw_busy[0]` |
|  |  | 5 | lw_lock0 | ro |  | `lw_lock[0]` |
|  |  | 6 | lw_nack0 | ro |  | `lw_nack[0]` |
|  |  | 11:8 | lw_cur0 | ro |  | current PL mask |
|  |  | 14:12 | sub_a0 | ro |  | `dl_sub_state[0][0]` |
|  |  | 18:16 | sub_b0 | ro |  | `dl_sub_state[0][1]` |
|  |  | 23:20 | res_err0 | ro |  | `dl_res_err[0]` |
| 0x044 | LINK_P1 | 1:0 | link_state1 | ro |  | Link status of port 1. 0 Down, 1 Idle, 2 NOP, 3 Up |
|  |  | 2 | link_up1 | ro |  | `link_up[1]` |
|  |  | 3 | peer_init1 | ro |  | `tl_peer_init_done[1]` |
|  |  | 4 | lw_busy1 | ro |  | `lw_busy[1]` |
|  |  | 5 | lw_lock1 | ro |  | `lw_lock[1]` |
|  |  | 6 | lw_nack1 | ro |  | `lw_nack[1]` |
|  |  | 11:8 | lw_cur1 | ro |  | current PL mask |
|  |  | 14:12 | sub_a1 | ro |  | `dl_sub_state[1][0]` |
|  |  | 18:16 | sub_b1 | ro |  | `dl_sub_state[1][1]` |
|  |  | 23:20 | res_err1 | ro |  | `dl_res_err[1]` |
| 0x048 | LINK_P2 | 1:0 | link_state2 | ro |  | Link status of port 2. 0 Down, 1 Idle, 2 NOP, 3 Up |
|  |  | 2 | link_up2 | ro |  | `link_up[2]` |
|  |  | 3 | peer_init2 | ro |  | `tl_peer_init_done[2]` |
|  |  | 4 | lw_busy2 | ro |  | `lw_busy[2]` |
|  |  | 5 | lw_lock2 | ro |  | `lw_lock[2]` |
|  |  | 6 | lw_nack2 | ro |  | `lw_nack[2]` |
|  |  | 11:8 | lw_cur2 | ro |  | current PL mask |
|  |  | 14:12 | sub_a2 | ro |  | `dl_sub_state[2][0]` |
|  |  | 18:16 | sub_b2 | ro |  | `dl_sub_state[2][1]` |
|  |  | 23:20 | res_err2 | ro |  | `dl_res_err[2]` |
| 0x04C | LINK_P3 | 1:0 | link_state3 | ro |  | Link status of port 3. 0 Down, 1 Idle, 2 NOP, 3 Up |
|  |  | 2 | link_up3 | ro |  | `link_up[3]` |
|  |  | 3 | peer_init3 | ro |  | `tl_peer_init_done[3]` |
|  |  | 4 | lw_busy3 | ro |  | `lw_busy[3]` |
|  |  | 5 | lw_lock3 | ro |  | `lw_lock[3]` |
|  |  | 6 | lw_nack3 | ro |  | `lw_nack[3]` |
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
|  |  | 12 | ras_ctl_err | ro |  | UPLI Control Error |
|  |  | 13 | ras_poison | ro |  | UPLI Data Error (poisoned) |
|  |  | 16 | ras_first_vld | ro |  | `ras_stat.first_vld` |
|  |  | 17 | ras_first_type | ro |  | 0 Link Down, 1 Control Error |
|  |  | 19:18 | ras_first_port | ro |  | `ras_stat.first_port` |
| 0x304 | RAS_DROP_CNT | 31:0 | ras_drop_cnt | ro |  | Beats dropped in TL Drop Mode. `ras_stat.drop_cnt` |
| 0x308 | RAS_POISON_CNT | 31:0 | ras_poison_cnt | ro |  | Beats poisoned for UPLI Data Errors. `ras_stat.poison_cnt` |
| 0x30C | PAR_ERR | 18:0 | par_err_log | w1c | 0 | UPLI parity errors found (CS 3.1.1), per check. control: [0] ReqVld [1] Req [2] ReqAddr [3] OrigDataVld [4] OrigDataFields [5] RdRspVld [6] RdRsp [7] WrRspVld [8] WrRsp, [12:9] CreditVld of ReqCredit OrigDataCredit RdRspCredit WrRspCredit, [16:13] their Credit fields; data: [17] OrigData / ByteEn [18] RdRspData |
