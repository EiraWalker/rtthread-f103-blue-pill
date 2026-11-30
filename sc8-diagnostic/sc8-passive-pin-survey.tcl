# Passive SC8 signal survey via SWD; no GPIO mode/latch or UART writes.
proc rd {addr} { lindex [read_memory $addr 32 1] 0 }
proc wr {addr val} { write_memory $addr 32 [list $val] }
proc observe {} {
    set a [expr {[rd 0x40010808] & 0x1fff}]
    set b [expr {[rd 0x40010c08] & 0xffff}]
    set t0 [clock milliseconds]
    set n 0
    set lastt 0
    echo [format "INITIAL A=%04x B=%04x" $a $b]
    while {$lastt < 6500} {
        set pa [expr {[rd 0x40010808] & 0x1fff}]
        set pb [expr {[rd 0x40010c08] & 0xffff}]
        set lastt [expr {[clock milliseconds] - $t0}]
        incr n
        if {$a != $pa || $b != $pb} {
            echo [format "EDGE %5d A=%04x B=%04x" $lastt $pa $pb]
            set a $pa
            set b $pb
        }
    }
    echo "SAMPLES $n WALL_MS $lastt"
}
set rcc [rd 0x40021018]
if {($rcc & 4) == 0 || ([rd 0xe0042000] & 0xfff) != 0x410} { error "Unexpected target state" }
set rc [catch {
    if {($rcc & 8) == 0} { wr 0x40021018 [expr {$rcc | 8}] }
    echo [format "PORT_A CRL=%08x CRH=%08x ODR=%04x" [rd 0x40010800] [rd 0x40010804] [rd 0x4001080c]]
    echo [format "PORT_B CRL=%08x CRH=%08x ODR=%04x" [rd 0x40010c00] [rd 0x40010c04] [rd 0x40010c0c]]
    observe
} msg]
if {($rcc & 8) == 0} {
    set now [rd 0x40021018]
    wr 0x40021018 [expr {$now & ~8}]
}
if {[rd 0x40021018] != $rcc} { error "GPIO clock restoration could not be confirmed" }
echo "GPIO clock state restored"
if {$rc} { error $msg }
