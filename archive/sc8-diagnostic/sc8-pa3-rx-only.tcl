# Blue Pill SC8: receive-only capture of PA3/USART2 using otherwise idle DMA1 ch6.
# Requires the byte-matched flashinfo-128k image, USB CDC entirely inactive, and
# the live PA3 edge survey. Does not drive PA2, alter pins, halt/reset or write flash.
proc rd {addr {width 32} {count 1}} { return [read_memory $addr $width $count] }
proc one {addr} { return [lindex [rd $addr] 0] }
proc wr {addr val} { write_memory $addr 32 [list $val] }
proc check {condition message} { if {![uplevel 1 [list expr $condition]]} { error $message } }
proc usb_idle {} {
    set configured [lindex [rd 0x20000846 8 1] 0]
    lassign [rd 0x20001df8 8 2] state old_state
    set idx [one 0x2000084c]
    return [expr {$configured == 0 && ($state == 1 || ($state == 4 && $old_state == 1)) && $idx == 0}]
}
set storage 0x200011f0
set capacity 96
set ahb [one 0x40021014]
set apb [one 0x4002101c]
set pclk [one 0x40021004]
set tick_before [one 0x20001f1c]
check {([one 0xe0042000] & 0xfff) == 0x410 && [one 0x08000004] == 0x08002949} "Unexpected target image"
check {$pclk == 0x001d840a && [one 0x40013808] == 0x271} "Unexpected clock configuration; cannot set 9600 baud safely"
check {($ahb & 1) == 0 && ($apb & (1 << 17)) == 0} "DMA1/USART2 not both inactive"
check {([one 0x40010800] & 0xf000) == 0x4000 && ([one 0x40010004] & 8) == 0} "PA3 not idle floating USART2 RX default pin"
check {[usb_idle]} "USB CDC busy or configured; refusing to use inactive receive-ring tail as scratch"
set original [rd $storage 32 24]
foreach word $original { check {$word == 0} "Unexpected USB scratch contents; refusing to overwrite" }
set clocks_armed 0
set capture_armed 0
set rc [catch {
    set clocks_armed 1
    wr 0x40021014 [expr {$ahb | 1}]
    wr 0x4002101c [expr {$apb | (1 << 17)}]
    check {([one 0x40021014] & 1) && ([one 0x4002101c] & (1 << 17))} "Peripheral clock enable readback failed"
    set dma [rd 0x4002006c 32 4]
    set uart [rd 0x40004408 32 4]
    set flags [expr {[one 0x40020000] & 0x00f00000}]
    check {([lindex $dma 0] & 1) == 0 && $flags == 0 && [lindex $uart 1] == 0 && [lindex $uart 3] == 0} "DMA channel or USART2 registers not idle"
    check {[usb_idle] && [rd $storage 32 24] eq $original} "USB state changed before capture"
    set capture_armed 1
    wr 0x40004408 3750
    wr 0x40004410 0
    wr 0x40004414 0x40
    wr 0x40020070 $capacity
    wr 0x40020074 0x40004404
    wr 0x40020078 $storage
    wr 0x4002006c 0x81
    wr 0x4000440c 0x2004 ;# UE+RE only, TE remains disabled.
    for {set n 0} {$n < 38} {incr n} {
        sleep 100
        check {[usb_idle]} "USB state changed during capture"
    }
    set received [expr {$capacity - [one 0x40020070]}]
    set status [one 0x40004400]
    wr 0x4000440c 0
    wr 0x4002006c 0
    check {$received >= 0 && $received <= $capacity} "Invalid DMA transfer count"
    echo [format "USART2_RX_PA3 BAUD=9600 RECEIVED=%d SR=0x%04x" $received $status]
    if {$received > 0} { echo "SC8_RAW [rd $storage 8 $received]" }
} err]
set clean_rc [catch { if {$capture_armed} {
    wr 0x4000440c 0
    wr 0x4002006c 0
    wr 0x40020004 0x00f00000
    wr 0x40004414 [lindex $uart 3]
    wr 0x40004410 [lindex $uart 2]
    wr 0x40004408 [lindex $uart 0]
    set ignored [rd 0x40004400 32 2] ;# clear diagnostic-only RX flags
    wr 0x4000440c [lindex $uart 1]
    wr 0x40020070 [lindex $dma 1]
    wr 0x40020074 [lindex $dma 2]
    wr 0x40020078 [lindex $dma 3]
    wr 0x4002006c [lindex $dma 0]
    check {[usb_idle]} "USB concurrently activated: refusing to overwrite live buffer contents"
    write_memory $storage 32 $original
    check {[rd $storage 32 24] eq $original && [rd 0x40004408 32 4] eq $uart && [rd 0x4002006c 32 4] eq $dma} "Diagnostic state restoration did not read back"
} } clean_err]
if {$clocks_armed} {
    wr 0x40021014 [expr {[one 0x40021014] & ~1}]
    wr 0x4002101c [expr {[one 0x4002101c] & ~(1 << 17)}]
    check {[one 0x40021014] == $ahb && [one 0x4002101c] == $apb} "Diagnostic clock restoration did not read back"
}
set tick_after [one 0x20001f1c]
check {$tick_before != $tick_after} "RT-Thread tick did not advance"
echo [format "RESTORED TICKS %08x %08x" $tick_before $tick_after]
if {$clean_rc} { error $clean_err }
if {$rc} { error $err }
