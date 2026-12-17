// Generated file, do not edit. Source: spec/yaml/*.yaml, generator: scripts/gen_fields.py
// UALink Common Spec Rev 2.0

// definitions-only package: not every constant is referenced, parity functions read part of a struct
/* verilator lint_off UNUSEDPARAM */
/* verilator lint_off UNUSEDSIGNAL */
package ualink_pkg;

  // ---------------------------------------------------------------- constants
  localparam int unsigned SECTOR_BITS    = 32;
  localparam int unsigned HALF_FLIT_BITS = 256;
  localparam int unsigned FLIT_BITS      = 512;
  localparam int unsigned UPLI_PORTS     = 4;
  localparam int unsigned BEAT_BYTES     = 64;

  // ---------------------------------------------------------------- enums
  // Table 2-12
  typedef enum logic [5:0] {
    REQ_CMD_READ = 6'h3,
    REQ_CMD_READ_REDUCE = 6'h4,
    REQ_CMD_BLOCK_READ = 6'h5,
    REQ_CMD_BLOCK_COLL_INVOKE = 6'h20,
    REQ_CMD_BLOCK_COLL_ALLOCATE = 6'h21,
    REQ_CMD_BLOCK_COLL_DEALLOCATE = 6'h22,
    REQ_CMD_BLOCK_WRITE_FULL = 6'h23,
    REQ_CMD_WRITE_MULTICAST = 6'h26,
    REQ_CMD_WRITE_FULL_MULTICAST = 6'h27,
    REQ_CMD_WRITE = 6'h28,
    REQ_CMD_WRITE_FULL = 6'h29,
    REQ_CMD_UPLI_WRITE_MSG = 6'h2a,
    REQ_CMD_ATOMIC_R = 6'h30,
    REQ_CMD_ATOMIC_NR = 6'h32,
    REQ_CMD_ATOMIC_NR_MULTICAST = 6'h33
  } req_cmd_e;

  // Table 5-33
  typedef enum logic [2:0] {
    CMP_CMD_READ = 3'h0,
    CMP_CMD_READ_REDUCE = 3'h1,
    CMP_CMD_BLOCK_READ = 3'h2,
    CMP_CMD_WRITE_MULTICAST = 3'h3,
    CMP_CMD_WRITE = 3'h4,
    CMP_CMD_WRITE_FULL_MULTICAST = 3'h5,
    CMP_CMD_WRITE_FULL = 3'h6,
    CMP_CMD_BLOCK_WRITE_FULL = 3'h7
  } cmp_cmd_e;

  // Table 2-16
  typedef enum logic [3:0] {
    RDRSP_STATUS_OKAY = 4'h0,
    RDRSP_STATUS_TARGET_ABORT = 4'h2,
    RDRSP_STATUS_DECODE_ERROR = 4'h3,
    RDRSP_STATUS_PROT_VIOLATION = 4'h6,
    RDRSP_STATUS_CMPTO = 4'h8,
    RDRSP_STATUS_INC_MIXED = 4'he
  } rdrsp_status_e;

  // Table 2-19
  typedef enum logic [3:0] {
    WRRSP_STATUS_OKAY = 4'h0,
    WRRSP_STATUS_TARGET_ABORT = 4'h2,
    WRRSP_STATUS_DECODE_ERROR = 4'h3,
    WRRSP_STATUS_PROT_VIOLATION = 4'h6,
    WRRSP_STATUS_CMPTO = 4'h8,
    WRRSP_STATUS_INC_MIXED = 4'he,
    WRRSP_STATUS_ISOLATE = 4'hf
  } wrrsp_status_e;

  // Table 2-15 RdRspTypeInfo / Table 2-18 WrRspTypeInfo
  typedef enum logic [1:0] {
    RSP_TYPE_INFO_UNICAST = 2'h0,
    RSP_TYPE_INFO_COLLECTIVE = 2'h2,
    RSP_TYPE_INFO_BLOCK = 2'h3
  } rsp_type_info_e;

  // Table 2-13
  typedef enum logic [7:0] {
    WRITE_MSG_TYPE_NOP = 8'h0,
    WRITE_MSG_TYPE_KEYROLL_REQ_CHANNEL = 8'h1,
    WRITE_MSG_TYPE_KEYROLL_RDRSP_CHANNEL = 8'h2,
    WRITE_MSG_TYPE_KEYROLL_WRRSP_CHANNEL = 8'h3
  } write_msg_type_e;

  // Table 2-6
  typedef enum logic [2:0] {
    ROUND_MODE_RNE = 3'h0,
    ROUND_MODE_RNA = 3'h1,
    ROUND_MODE_RZ = 3'h2,
    ROUND_MODE_RU = 3'h3,
    ROUND_MODE_RD = 3'h4,
    ROUND_MODE_SR = 3'h7
  } round_mode_e;

  // Table 2-11
  typedef enum logic [1:0] {
    ATOMIC_OPSIZE_B32 = 2'h0,
    ATOMIC_OPSIZE_B64 = 2'h1,
    ATOMIC_OPSIZE_B16 = 2'h2,
    ATOMIC_OPSIZE_B8 = 2'h3
  } atomic_opsize_e;

  // TL control field type (FTYPE, Table 5-27)
  typedef enum logic [3:0] {
    FTYPE_FC_NOP = 4'h0,
    FTYPE_UNC_REQ = 4'h1,
    FTYPE_UNC_RSP = 4'h2,
    FTYPE_CMP_REQ = 4'h3,
    FTYPE_CMP_RSP_SB = 4'h4,
    FTYPE_CMP_RSP_MB = 4'h5,
    FTYPE_CMP_RSP_SB_BLK = 4'h6,
    FTYPE_CMP_RSP_MB_BLK = 4'h7
  } ftype_e;

  // TL message half-flit type (Table 5-28)
  typedef enum logic [7:0] {
    MSG_NOP = 8'h00,
    MSG_INIT_CREDIT_DONE = 8'h01,
    MSG_DATA_POISONED = 8'h20
  } tl_msg_e;

  // sectors occupied by each FTYPE
  function automatic int unsigned ftype_sectors(logic [3:0] ft);
    case (ft)
      4'h0: return 1;
      4'h1: return 4;
      4'h2: return 2;
      4'h3: return 2;
      4'h4: return 1;
      4'h5: return 1;
      4'h6: return 1;
      4'h7: return 1;
      default: return 0;  // illegal FTYPE
    endcase
  endfunction

  // ReqCmd data kind (Table 2-12); REQ_DATA_RSVD = reserved command
  typedef enum logic [1:0] {
    REQ_DATA_NONE = 2'd0,
    REQ_DATA_WRITE = 2'd1,
    REQ_DATA_ATOMIC = 2'd2,
    REQ_DATA_RSVD = 2'd3
  } req_data_e;

  function automatic req_data_e req_cmd_data_kind(logic [5:0] cmd);
    case (cmd)
      6'h03: return REQ_DATA_NONE;
      6'h04: return REQ_DATA_NONE;
      6'h05: return REQ_DATA_NONE;
      6'h20: return REQ_DATA_WRITE;
      6'h21: return REQ_DATA_WRITE;
      6'h22: return REQ_DATA_WRITE;
      6'h23: return REQ_DATA_WRITE;
      6'h26: return REQ_DATA_WRITE;
      6'h27: return REQ_DATA_WRITE;
      6'h28: return REQ_DATA_WRITE;
      6'h29: return REQ_DATA_WRITE;
      6'h2a: return REQ_DATA_WRITE;
      6'h30: return REQ_DATA_ATOMIC;
      6'h32: return REQ_DATA_ATOMIC;
      6'h33: return REQ_DATA_ATOMIC;
      6'h08, 6'h09, 6'h0a, 6'h0b, 6'h0c, 6'h0d, 6'h0e, 6'h0f: return REQ_DATA_NONE;  // VDC_READ
      6'h2c, 6'h2d, 6'h2e, 6'h2f: return REQ_DATA_WRITE;  // VDC_WRITE
      6'h3c, 6'h3d, 6'h3e, 6'h3f: return REQ_DATA_ATOMIC;  // VDC_ATOMIC
      default: return REQ_DATA_RSVD;
    endcase
  endfunction

  // the request's data half-flits are followed by a byte-enable half-flit (5.1.1)
  function automatic logic req_cmd_has_be(logic [5:0] cmd);
    case (cmd)
      6'h26, 6'h28, 6'h30, 6'h32, 6'h33, 6'h2c, 6'h2d, 6'h2e, 6'h2f, 6'h3c, 6'h3d, 6'h3e, 6'h3f: return 1'b1;
      default: return 1'b0;
    endcase
  endfunction

  // ReqCmd -> compressed CMD (Table 5-33); bit 3 = the command has a compressed form
  function automatic logic [3:0] req_cmd_to_cmp(logic [5:0] cmd);
    case (cmd)
      6'h03: return 4'h8;
      6'h04: return 4'h9;
      6'h05: return 4'ha;
      6'h26: return 4'hb;
      6'h28: return 4'hc;
      6'h27: return 4'hd;
      6'h29: return 4'he;
      6'h23: return 4'hf;
      default: return 4'h0;
    endcase
  endfunction

  // compressed CMD -> ReqCmd (Table 5-33)
  function automatic logic [5:0] cmp_to_req_cmd(logic [2:0] c);
    case (c)
      3'd0: return 6'h03;
      3'd1: return 6'h04;
      3'd2: return 6'h05;
      3'd3: return 6'h26;
      3'd4: return 6'h28;
      3'd5: return 6'h27;
      3'd6: return 6'h29;
      3'd7: return 6'h23;
      default: return 6'h0;
    endcase
  endfunction

  // ---------------------------------------------------------------- TL credits (5.8)
  // classes in Table 5-26 order; key 0 = pool credit, key 1+v = VC v credit
  localparam int unsigned CR_REQ_CMD  = 0;
  localparam int unsigned CR_RSP_CMD  = 1;
  localparam int unsigned CR_REQ_DATA = 2;
  localparam int unsigned CR_RSP_DATA = 3;
  localparam int unsigned CR_CLASSES  = 4;
  localparam int unsigned CR_KEYS     = 5;
  // credits granted by the peer in one control HF (FC fields OR-ed per class/key, <= 31)
  typedef logic [CR_CLASSES-1:0][CR_KEYS-1:0][4:0] tl_fc_add_t;
  // credits the local Rx frees in one cycle (<= 3 per class/key)
  typedef logic [CR_CLASSES-1:0][CR_KEYS-1:0][1:0] tl_cr_ret_t;

  // ---------------------------------------------------------------- TL control field structs
  // Table 5-40: Flow Control / NOP field; all zeros = NOP  (1 sector)
  typedef struct packed {
    logic [3:0]      ftype;  // [31:28]
    logic [5:0]      req_cmd;  // [27:22]
    logic [5:0]      rsp_cmd;  // [21:16]
    logic [7:0]      req_data;  // [15:8]
    logic [7:0]      rsp_data;  // [7:0]
  } tl_fc_nop_t;

  // Table 5-29: Uncompressed Request  (4 sector)
  typedef struct packed {
    logic [3:0]      ftype;  // [127:124]
    logic [5:0]      cmd;  // [123:118]
    logic [1:0]      vchan;  // [117:116]
    logic [1:0]      asi;  // [115:114]
    logic [10:0]     tag;  // [113:103]
    logic            pool;  // [102:102]
    logic [7:0]      attr;  // [101:94]
    logic [5:0]      len;  // [93:88]
    logic [7:0]      metadata;  // [87:80]
    logic [54:0]     addr;  // [79:25]
    logic [9:0]      srcaccid;  // [24:15]
    logic [9:0]      dstaccid;  // [14:5]
    logic            cload;  // [4:4]
    logic [1:0]      cway;  // [3:2]
    logic [1:0]      numbeats;  // [1:0]
  } tl_unc_req_t;

  // Table 5-30: Uncompressed Response (Read or Write)  (2 sector)
  typedef struct packed {
    logic [3:0]      ftype;  // [63:60]
    logic [1:0]      vchan;  // [59:58]
    logic [10:0]     tag;  // [57:47]
    logic            pool;  // [46:46]
    logic [1:0]      len;  // [45:44]
    logic [1:0]      offset;  // [43:42]
    logic [3:0]      status;  // [41:38]
    logic            rd_wr;  // [37:37]
    logic            last;  // [36:36]
    logic [9:0]      srcaccid;  // [35:26]
    logic [9:0]      dstaccid;  // [25:16]
    logic [1:0]      rsptype;  // [15:14]
    logic [13:0]     spare;  // [13:0]
  } tl_unc_rsp_t;

  // Table 5-31: Compressed Request (address hits Tx address cache)  (2 sector)
  typedef struct packed {
    logic [3:0]      ftype;  // [63:60]
    logic [2:0]      cmd;  // [59:57]
    logic [1:0]      vchan;  // [56:55]
    logic [1:0]      asi;  // [54:53]
    logic [10:0]     tag;  // [52:42]
    logic            pool;  // [41:41]
    logic [1:0]      len;  // [40:39]
    logic [2:0]      metadata;  // [38:36]
    logic [13:0]     addr;  // [35:22]
    logic [9:0]      srcaccid;  // [21:12]
    logic [9:0]      dstaccid;  // [11:2]
    logic [1:0]      cway;  // [1:0]
  } tl_cmp_req_t;

  // Table 5-34: Compressed single-beat Read/AtomicR/ReadReduce response  (1 sector)
  typedef struct packed {
    logic [3:0]      ftype;  // [31:28]
    logic [1:0]      vchan;  // [27:26]
    logic [10:0]     tag;  // [25:15]
    logic            pool;  // [14:14]
    logic [9:0]      dstaccid;  // [13:4]
    logic [1:0]      offset;  // [3:2]
    logic            last;  // [1:1]
    logic            inc;  // [0:0]
  } tl_cmp_rsp_sb_t;

  // Table 5-37: Compressed Write or multi-beat Read response  (1 sector)
  typedef struct packed {
    logic [3:0]      ftype;  // [31:28]
    logic [1:0]      vchan;  // [27:26]
    logic [10:0]     tag;  // [25:15]
    logic            pool;  // [14:14]
    logic [9:0]      dstaccid;  // [13:4]
    logic [1:0]      len;  // [3:2]
    logic            rd_wr;  // [1:1]
    logic            inc;  // [0:0]
  } tl_cmp_rsp_mb_t;

  // Table 5-35: Compressed single-beat BlockRead response (see notes: FTYPE 0x6 from the table header)  (1 sector)
  typedef struct packed {
    logic [3:0]      ftype;  // [31:28]
    logic [1:0]      vchan;  // [27:26]
    logic [10:0]     tag;  // [25:15]
    logic            pool;  // [14:14]
    logic [9:0]      dstaccid;  // [13:4]
    logic [1:0]      offset;  // [3:2]
    logic            last;  // [1:1]
    logic            spare;  // [0:0]
  } tl_cmp_rsp_sb_blk_t;

  // Table 5-38: Compressed BlockWriteFull or multi-beat BlockRead response  (1 sector)
  typedef struct packed {
    logic [3:0]      ftype;  // [31:28]
    logic [1:0]      vchan;  // [27:26]
    logic [10:0]     tag;  // [25:15]
    logic            pool;  // [14:14]
    logic [9:0]      dstaccid;  // [13:4]
    logic [1:0]      len;  // [3:2]
    logic            rd_wr;  // [1:1]
    logic            spare;  // [0:0]
  } tl_cmp_rsp_mb_blk_t;

  typedef struct packed {
    logic            t;
    logic [1:0]      vc;
    logic [2:0]      count;
  } fc_cmd_t;

  typedef struct packed {
    logic            t;
    logic [1:0]      vc;
    logic [4:0]      count;
  } fc_data_t;

  // ---------------------------------------------------------------- UPLI channel payload structs
  // excluding *Vld and parity; the first signal is in the highest bits
  // Table 2-2  Req*  driver=originator  (189 bits)
  typedef struct packed {
    logic [1:0]      port_id;
    logic [1:0]      asi;
    logic [63:0]     auth_tag;
    logic [9:0]      src_phys_acc_id;
    logic [9:0]      dst_phys_acc_id;
    logic [10:0]     tag;
    logic [1:0]      num_beats;
    logic [56:0]     addr;
    logic [5:0]      cmd;
    logic [5:0]      len;
    logic [7:0]      attr;
    logic [7:0]      meta_data;
    logic [1:0]      vc;
    logic            pool;
  } upli_req_t;

  // Table 2-15  RdRsp*  driver=completer  (624 bits)
  typedef struct packed {
    logic [1:0]      port_id;
    logic [63:0]     auth_tag;
    logic [9:0]      src_phys_acc_id;
    logic [9:0]      dst_phys_acc_id;
    logic [10:0]     tag;
    logic [1:0]      num_beats;
    logic [511:0]    data;
    logic [3:0]      status;
    logic [1:0]      offset;
    logic            last;
    logic            data_error;
    logic [1:0]      rsp_type;
    logic [1:0]      vc;
    logic            pool;
  } upli_rdrsp_t;

  // Table 2-18  WrRsp*  driver=completer  (106 bits)
  typedef struct packed {
    logic [1:0]      port_id;
    logic [63:0]     auth_tag;
    logic [9:0]      src_phys_acc_id;
    logic [9:0]      dst_phys_acc_id;
    logic [10:0]     tag;
    logic [3:0]      status;
    logic [1:0]      rsp_type;
    logic [1:0]      vc;
    logic            pool;
  } upli_wrrsp_t;

  // Table 2-21  OrigData*  driver=originator  (585 bits)
  typedef struct packed {
    logic [1:0]      port_id;
    logic [511:0]    data;
    logic [63:0]     byte_en;
    logic [1:0]      offset;
    logic            last;
    logic            error;
    logic [1:0]      vc;
    logic            pool;
  } upli_origdata_t;

  // credit return (same shape for all channels, opposite direction)
  typedef struct packed {
    logic [3:0] init_done;
    logic [3:0] vld;
    logic [3:0] pool;
    logic [UPLI_PORTS-1:0][1:0] vc;  // CreditPort[n]VC
    logic [UPLI_PORTS-1:0][1:0] num;  // CreditPort[n]Num
  } upli_credit_t;

  // ---------------------------------------------------------------- even-parity functions
  function automatic logic req_auth_tag_parity(upli_req_t p);
    return ^{p.auth_tag};
  endfunction
  function automatic logic req_addr_parity(upli_req_t p);
    return ^{p.addr};
  endfunction
  function automatic logic req_parity(upli_req_t p);
    return ^{p.tag, p.len, p.attr, p.cmd,
             p.meta_data, p.vc, p.asi, p.src_phys_acc_id,
             p.dst_phys_acc_id, p.port_id, p.num_beats, p.pool
            };
  endfunction
  function automatic logic rdrsp_auth_tag_parity(upli_rdrsp_t p);
    return ^{p.auth_tag};
  endfunction
  function automatic logic [7:0] rdrsp_data_parity(upli_rdrsp_t p);
    for (int i = 0; i < 8; i++) rdrsp_data_parity[i] = ^p.data[i*64 +: 64];
  endfunction
  function automatic logic rdrsp_parity(upli_rdrsp_t p);
    return ^{p.rsp_type, p.tag, p.status, p.offset,
             p.last, p.num_beats, p.vc, p.src_phys_acc_id,
             p.dst_phys_acc_id, p.port_id, p.data_error, p.pool
            };
  endfunction
  function automatic logic wrrsp_auth_tag_parity(upli_wrrsp_t p);
    return ^{p.auth_tag};
  endfunction
  function automatic logic wrrsp_parity(upli_wrrsp_t p);
    return ^{p.rsp_type, p.tag, p.status, p.src_phys_acc_id,
             p.dst_phys_acc_id, p.port_id, p.vc, p.pool
            };
  endfunction
  function automatic logic [7:0] origdata_parity(upli_origdata_t p);
    for (int i = 0; i < 8; i++) origdata_parity[i] = ^p.data[i*64 +: 64];
  endfunction
  function automatic logic origdata_byte_en_parity(upli_origdata_t p);
    return ^{p.byte_en};
  endfunction
  function automatic logic origdata_fields_parity(upli_origdata_t p);
    return ^{p.last, p.error, p.offset, p.port_id,
             p.vc, p.pool
            };
  endfunction
  function automatic logic credit_parity(upli_credit_t c);
    return ^{c.vc, c.num, c.pool};
  endfunction

endpackage : ualink_pkg
/* verilator lint_on UNUSEDSIGNAL */
/* verilator lint_on UNUSEDPARAM */
