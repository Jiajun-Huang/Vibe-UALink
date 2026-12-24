// UPLI receive-buffer configuration (CS 2.6: credits are per port, per channel, pool and / or per VC).
//
// upli_bufs_t: the buffers of one inbound channel, [port][class]; class 0..3 = VC credits of that VC,
// 4 = pool credits. Ports, and the VCs of one port, need not have equal counts.
package upli_cfg_pkg;
  typedef logic [3:0][4:0][15:0] upli_bufs_t;

  // saturates, so that the CNT_W check of the receiver still sees an oversized count
  function automatic logic [15:0] upli_sat16(int n);
    return (n > 65535) ? 16'hFFFF : 16'(n);
  endfunction

  // the same counts on every port: pool credits, and vc credits for each of VCs 0..num_vc-1
  function automatic upli_bufs_t upli_bufs_same(int pool, int vc, int num_vc);
    for (int p = 0; p < 4; p++) begin
      for (int v = 0; v < 4; v++) upli_bufs_same[p][v] = (v < num_vc) ? upli_sat16(vc) : 16'd0;
      upli_bufs_same[p][4] = upli_sat16(pool);
    end
  endfunction
endpackage : upli_cfg_pkg
