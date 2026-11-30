# STM32F103 SWD I2C diagnostic. Only GPIOB and its RCC gate are written.
# Run only with the expected firmware (image matched) and no I2C pin owner.
proc rd {addr} { return [lindex [read_memory $addr 32 1] 0] }
proc wr {addr val} { write_memory $addr 32 [list [expr {$val & 0xffffffff}]] }
proc check {condition message} { if {![uplevel 1 [list expr $condition]]} { error $message } }
proc pins {} { return [rd 0x40010c08] }
proc odr {} { return [rd 0x40010c0c] }
proc release {mask} { wr 0x40010c10 $mask }
proc low {mask} { wr 0x40010c10 [expr {$mask << 16}] }
proc sample {mask} { return [expr {([pins] & $mask) != 0}] }
proc set_modes {m1 m2} {
    global cfg saved_cfg sclk sdat shiftc shiftd
    set mask [expr {(15 << $shiftc) | (15 << $shiftd)}]
    set other [expr {[rd $cfg] & ~$mask}]
    check {$other == ($saved_cfg & ~$mask)} "other GPIOB modes changed"
    wr $cfg [expr {$other | ($m1 << $shiftc) | ($m2 << $shiftd)}]
}
proc line {mask high} {
    global sclk sdat weak modec moded
    if {!$weak} {
        if {$high} { release $mask } else { low $mask }
        return
    }
    # Emulate open drain with no push-pull high; release using weak input pullup.
    if {$high} { release $mask } else { low $mask }
    if {$mask == $sclk} { set modec [expr {$high ? 8 : 6}] } else { set moded [expr {$high ? 8 : 6}] }
    set_modes $modec $moded
}
proc scl_high {} {
    global sclk
    line $sclk 1
    for {set i 0} {$i < 6} {incr i} { if {[sample $sclk]} { return } ; sleep 1 }
    error "SCL held low"
}
proc start_bus {} {
    global sclk sdat
    line $sdat 1
    scl_high
    check {[sample $sdat]} "SDA not high before START"
    line $sdat 0
    check {![sample $sdat]} "SDA cannot be driven low"
    line $sclk 0
    check {![sample $sclk]} "SCL cannot be driven low"
}
proc stop_bus {} {
    global sdat sclk
    line $sclk 0
    line $sdat 0
    scl_high
    line $sdat 1
    check {[sample $sdat]} "SDA failed to release after STOP"
}
proc tx {x} {
    global sdat sclk
    for {set bit 7} {$bit >= 0} {incr bit -1} {
        set b [expr {($x >> $bit) & 1}]
        line $sdat $b
        scl_high
        check {[sample $sdat] == $b} "SDA state differs from write bit"
        line $sclk 0
    }
    line $sdat 1
    scl_high
    set ack [expr {![sample $sdat]}]
    line $sclk 0
    return $ack
}
proc rx {ack} {
    global sdat sclk
    set x 0
    line $sdat 1
    for {set bit 0} {$bit < 8} {incr bit} {
        scl_high
        set x [expr {($x << 1) | [sample $sdat]}]
        line $sclk 0
    }
    line $sdat [expr {!$ack}]
    scl_high
    line $sclk 0
    line $sdat 1
    return $x
}
proc write_bytes {data} {
    start_bus
    set ack [tx 0x70]
    foreach b $data { if {$ack} { set ack [tx $b] } }
    stop_bus
    return $ack
}
proc read_bytes {n} {
    start_bus
    set ack [tx 0x71]
    set data {}
    if {$ack} {
        for {set i 1} {$i <= $n} {incr i} { lappend data [rx [expr {$i < $n}]] }
    }
    stop_bus
    return $data
}
proc crc8 {data} {
    set crc 255
    foreach b $data {
        set crc [expr {$crc ^ $b}]
        for {set i 0} {$i < 8} {incr i} {
            set crc [expr {(($crc << 1) ^ (($crc & 128) ? 49 : 0)) & 255}]
        }
    }
    return $crc
}
proc test_bus {name} {
    global sclk sdat weak modec moded
    set mask [expr {$sclk | $sdat}]
    set passive [expr {[pins] & $mask}]
    # The weak pull-down is only used in input mode; it distinguishes a floating
    # input from a line with a pull-up strong enough to override the internal one.
    low $mask
    set_modes 8 8
    sleep 2
    set pd [expr {[pins] & $mask}]
    release $mask
    sleep 2
    set pu [expr {[pins] & $mask}]
    set weak [expr {$pd != $mask}]
    set modec 8
    set moded 8
    if {!$weak} { set_modes 6 6 }
    echo [format "BUS %s idle(SCL,SDA)=%d,%d weak-down=%d,%d weak-up=%d,%d weak-pullup-probe=%d" $name [expr {($passive & $sclk)!=0}] [expr {($passive & $sdat)!=0}] [expr {($pd & $sclk)!=0}] [expr {($pd & $sdat)!=0}] [expr {($pu & $sclk)!=0}] [expr {($pu & $sdat)!=0}] $weak]
    if {$pu != $mask} { echo "RESULT $name LINE_HELD_LOW under weak pullup"; return 0 }
    # Check that the other input stays high when only one line is pulled down.
    line $sclk 0
    set a [expr {[pins] & $mask}]
    line $sclk 1
    line $sdat 0
    set b [expr {[pins] & $mask}]
    line $sdat 1
    if {$a != $sdat || $b != $sclk} {
        echo [format "RESULT %s LINE_TEST_FAILED scl-low=0x%x sda-low=0x%x" $name $a $b]
        return 0
    }
    sleep 110
    set ack1 [write_bytes {}]
    sleep 5
    set ack2 [write_bytes {}]
    echo "RESULT $name ADDR_0x38_ACK $ack1 $ack2"
    if {!$ack1 && !$ack2} { return 0 }
    # 0x71 is the 0x38 read-address byte on the wire.
    set status [read_bytes 1]
    if {[llength $status] != 1} { echo "DETAIL $name STATUS_READ_NACK"; return 1 }
    echo [format "DETAIL %s STATUS 0x%02x" $name [lindex $status 0]]
    if {([lindex $status 0] & 0x18) != 0x18} { echo "DETAIL $name STATUS_NOT_READY; no initialization written"; return 1 }
    sleep 10
    if {![write_bytes {0xac 0x33 0x00}]} { echo "DETAIL $name MEASURE_COMMAND_NACK"; return 1 }
    sleep 95
    set data [read_bytes 7]
    if {[llength $data] != 7} { echo "DETAIL $name MEASURE_READ_NACK"; return 1 }
    set crc [crc8 [lrange $data 0 5]]
    echo "DETAIL $name MEASURE_DATA $data CRC_EXPECTED $crc"
    if {$crc == [lindex $data 6] && ([lindex $data 0] & 0x80) == 0} {
        lassign $data st b1 b2 b3 b4 b5 b6
        set rawh [expr {($b1 << 12) | ($b2 << 4) | ($b3 >> 4)}]
        set rawt [expr {(($b3 & 15) << 16) | ($b4 << 8) | $b5}]
        echo [format "CONFIRMED %s AHT20_PROTOCOL CRC_OK temp_C=%.2f humidity_pct=%.2f" $name [expr {200.0*$rawt/1048576.0-50.0}] [expr {100.0*$rawh/1048576.0}]]
        return 2
    }
    return 1
}
proc probe_pair {p q} {
    global cfg saved_cfg sclk sdat shiftc shiftd
    set name "PB$p/PB$q"
    set cfg [expr {$p < 8 ? 0x40010c00 : 0x40010c04}]
    set shiftc [expr {($p & 7) * 4}]
    set shiftd [expr {($q & 7) * 4}]
    set sclk [expr {1 << $p}]
    set sdat [expr {1 << $q}]
    set mask [expr {$sclk | $sdat}]
    set saved_cfg [rd $cfg]
    set saved_odr [odr]
    if {(($saved_cfg >> $shiftc) & 15) != 4 || (($saved_cfg >> $shiftd) & 15) != 4} {
        echo [format "RESULT %s SKIPPED GPIO not floating input (CR=0x%08x)" $name $saved_cfg]
        return 0
    }
    set rc [catch {test_bus $name} res]
    # Restore mode first (no output) then original output latch for just these pins.
    set_modes 4 4
    release [expr {$mask & $saved_odr}]
    low [expr {$mask & ~$saved_odr}]
    check {[rd $cfg] == $saved_cfg && [odr] == $saved_odr} "GPIO RESTORE NOT VERIFIED"
    echo "RESTORED $name GPIO_MODE_AND_ODR"
    if {$rc} { echo "RESULT $name TRANSACTION_ERROR $res"; return 0 }
    return $res
}
proc run_probe {} {
    set tick1 [rd 0x20001f1c]
    sleep 30
    set tick2 [rd 0x20001f1c]
    check {$tick1 != $tick2} "Original image tick did not advance"
    check {([rd 0xe0042000] & 0xfff) == 0x410} "Target is not STM32F103 medium density"
    set en2 [rd 0x40021018]
    set en1 [rd 0x4002101c]
    check {($en1 & 0x00600000) == 0} "Hardware I2C peripheral active, refusing to drive associated GPIO"
    set rc [catch {
        wr 0x40021018 [expr {$en2 | 8}]
        check {([rd 0x40021018] & 8) != 0} "GPIOB clock not enabled"
        echo [format "BEFORE RCC=0x%08x GPIO_CRL=0x%08x GPIO_CRH=0x%08x GPIO_IDR=0x%04x GPIO_ODR=0x%04x" $en2 [rd 0x40010c00] [rd 0x40010c04] [pins] [odr]]
        if {[probe_pair 6 7] == 0 && [probe_pair 8 9] == 0} { probe_pair 10 11 }
    } res]
    set now [rd 0x40021018]
    wr 0x40021018 [expr {($now & ~8) | ($en2 & 8)}]
    check {[rd 0x40021018] == $en2} "RCC RESTORE NOT VERIFIED"
    set tick3 [rd 0x20001f1c]
    sleep 30
    set tick4 [rd 0x20001f1c]
    check {$tick3 != $tick4} "Original image tick did not advance after test"
    echo "RESTORED RCC; RTTHREAD_TICKS $tick1 $tick2 $tick3 $tick4"
    if {$rc} { error $res }
}
if {[catch {run_probe} result]} { echo "PROBE_ERROR $result"; exit 1 }
