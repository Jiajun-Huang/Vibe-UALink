# Generic synthesis with Yosys + yosys-slang (full SystemVerilog frontend): make synth [SYNTH_TOP=...]
#
# Inputs (environment, set by the Makefile):
#   SYNTH_TOP     top module
#   SYNTH_FILES   source files, packages first
#   SYNTH_PARAMS  top parameter overrides, e.g. "NUM_PORTS=2 SEC=1" (optional)
#   SYNTH_OUT     output directory
#
# Technology independent: the cell counts and `stat -tech cmos` transistor estimate are for relative
# comparisons between versions of the design, not absolute area or timing. Fails on any latch.
yosys plugin -i slang

set top    $::env(SYNTH_TOP)
set out    $::env(SYNTH_OUT)
set files  [regexp -all -inline {\S+} $::env(SYNTH_FILES)]
set params {}
if {[info exists ::env(SYNTH_PARAMS)]} {
    foreach p [regexp -all -inline {\S+} $::env(SYNTH_PARAMS)] { lappend params -G $p }
}

# read_verilog defines SYNTHESIS by itself; read_slang does not, so define it (drops `ifndef SYNTHESIS checks)
yosys read_slang {*}$files --top $top -DSYNTHESIS {*}$params
yosys hierarchy -check -top $top
yosys proc
yosys tee -q -o $out/latches.txt select -list t:\$dlatch t:\$adlatch t:\$dlatchsr t:\$sr
yosys select -assert-none t:\$dlatch t:\$adlatch t:\$dlatchsr t:\$sr
yosys synth -top $top -flatten
yosys tee -o $out/stat.txt stat -tech cmos
