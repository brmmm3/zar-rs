// GetMatchesSpecN_2, SDK 26.03 Asm/x86/LzFindOpt.asm control-flow port.
// Upstream 0766b733fe3e06dd2a7f9a3cfbf2108ac73abd17, public domain.
// Negative offsets from the exclusive end retain the upstream child-first
// mismatch path and long-match copy. Match extension uses bounded u64 reads.
// Zero heads and non-descending children retain the checked oracle's errors.
// A-F and integer/direct-mode guards are established by bt_kernel.rs.
// x0 end, w1 position, x3 tree, x4 length, x5 output, x7 heads;
// x11/x12 child links, w13/w14 cyclic position/size, x15/x16 input/output
// ends, x17 initial maximum, x19 result, w20/w21 initial/current cut,
// x22/x23 lengths, x24 maximum, x25 pair, w26 delta, w27 child,
// x28 match end, x2 scan offset, x6 output count. No x18 or calls.
sub sp, sp, #80
stp x19, x20, [sp]
stp x21, x22, [sp, #16]
stp x23, x24, [sp, #32]
stp x25, x26, [sp, #48]
stp x27, x28, [sp, #64]
ldr x16, [sp, #80]
ldr x15, [sp, #88]
ldr x13, [sp, #96]
ldr w14, [sp, #104]
ldr x19, [sp, #112]
mov w20, w4
sub x4, x0, x2
add x4, x4, #1
sub x17, x6, x4
Lzar_Lneg_main:
ldr w26, [x7], #4
cbz w26, Lzar_Lneg_error
add x0, x0, #1
mov x6, x5
add x5, x5, #4
add x11, x3, x13, lsl #3
sub w27, w1, w26
cmp w1, w14
b.lo Lzar_Lneg_direct
cmp w26, w14
b.hs Lzar_Lneg_empty
subs w25, w13, w26
csel w8, w14, wzr, lo
add w25, w25, w8
b Lzar_Lneg_prepare
Lzar_Lneg_direct:
cmp w26, w1
b.eq Lzar_Lneg_empty
b.hi Lzar_Lneg_error
mov w25, w27
Lzar_Lneg_prepare:
add x12, x11, #4
neg x22, x4
mov x23, x22
mov x24, x17
mov w21, w20
.p2align 5
Lzar_Lneg_tree:
sub x28, x0, x26
cmp x22, x23
csel x2, x22, x23, lo
add x25, x3, x25, lsl #3
ldr w8, [x25]
ldrb w8, [x28, x2]
ldrb w9, [x0, x2]
cmp w9, w8
b.eq Lzar_Lneg_matched
b.lo Lzar_Lneg_left_zero
str w27, [x11]
ldr w27, [x25, #4]
add x11, x25, #4
b Lzar_Lneg_next
Lzar_Lneg_left_zero:
str w27, [x12]
ldr w27, [x25]
mov x12, x25
Lzar_Lneg_next:
sub w8, w1, w26
cmp w27, w8
b.hs Lzar_Lneg_error
subs w21, w21, #1
b.eq Lzar_Lneg_finish_tree
sub w26, w1, w27
cmp w1, w14
b.hs Lzar_Lneg_cyclic
mov w25, w27
cbnz w27, Lzar_Lneg_tree
b Lzar_Lneg_finish_tree
Lzar_Lneg_cyclic:
cmp w26, w14
b.hs Lzar_Lneg_finish_tree
subs w25, w13, w26
csel w8, w14, wzr, lo
add w25, w25, w8
b Lzar_Lneg_tree
.p2align 5
Lzar_Lneg_matched:
adds x2, x2, #1
b.eq Lzar_Lneg_full
// At least eight bytes remain iff the negative offset is <= -8.
Lzar_Lneg_words:
cmn x2, #8
b.hi Lzar_Lneg_tail
ldr x8, [x28, x2]
ldr x9, [x0, x2]
eor x8, x8, x9
cbnz x8, Lzar_Lneg_word_diff
adds x2, x2, #8
b.eq Lzar_Lneg_full
b Lzar_Lneg_words
Lzar_Lneg_word_diff:
rbit x8, x8
clz x8, x8
add x2, x2, x8, lsr #3
Lzar_Lneg_tail:
ldrb w8, [x28, x2]
ldrb w9, [x0, x2]
cmp w9, w8
b.ne Lzar_Lneg_mismatch
adds x2, x2, #1
b.ne Lzar_Lneg_tail
b Lzar_Lneg_full
Lzar_Lneg_mismatch:
b.lo Lzar_Lneg_left_match
str w27, [x11]
ldr w27, [x25, #4]
add x11, x25, #4
mov x23, x2
b Lzar_Lneg_max
Lzar_Lneg_left_match:
str w27, [x12]
ldr w27, [x25]
mov x12, x25
mov x22, x2
Lzar_Lneg_max:
cmp x24, x2
b.hs Lzar_Lneg_next
mov x24, x2
add w8, w2, w4
sub w9, w26, #1
stp w8, w9, [x5], #8
b Lzar_Lneg_next
Lzar_Lneg_finish_tree:
str wzr, [x12]
str wzr, [x11]
sub x8, x5, x6
lsr x8, x8, #2
sub w8, w8, #1
str w8, [x6]
b Lzar_Lneg_advance
Lzar_Lneg_empty:
str xzr, [x11]
str wzr, [x6]
Lzar_Lneg_advance:
add w1, w1, #1
add w13, w13, #1
cmp x5, x16
b.hs Lzar_Lneg_done
cmp x7, x15
b.ne Lzar_Lneg_main
b Lzar_Lneg_done
Lzar_Lneg_full:
ldp w8, w9, [x25]
str w8, [x11]
str w9, [x12]
sub w10, w26, #1
stp w4, w10, [x5], #8
sub x8, x5, x6
lsr x8, x8, #2
sub w8, w8, #1
str w8, [x6]
add w1, w1, #1
add w13, w13, #1
cmp x7, x15
b.eq Lzar_Lneg_done
cmp x5, x16
b.hs Lzar_Lneg_done
ldr w8, [x7]
cmp w8, w26
b.ne Lzar_Lneg_main
ldrb w8, [x28]
ldrb w9, [x0]
cmp w8, w9
b.ne Lzar_Lneg_main
// Copy consecutive matching nodes, wrapping only the source. A bounds the
// destination run before the cyclic end; each copied node was initialized.
add x25, x3, x13, lsl #3
subs w8, w13, w26
csel w9, w14, wzr, lo
add w8, w8, w9
add x11, x3, x8, lsl #3
add x12, x3, x14, lsl #3
.p2align 5
Lzar_Lneg_long:
add x7, x7, #4
ldr x8, [x11], #8
str x8, [x25], #8
cmp x11, x12
csel x11, x3, x11, eq
mov w8, #2
stp w8, w4, [x5]
str w10, [x5, #8]
add x5, x5, #12
add x0, x0, #1
add x28, x28, #1
add w1, w1, #1
add w13, w13, #1
cmp x7, x15
b.eq Lzar_Lneg_done
ldr w8, [x7]
cmp w8, w26
b.ne Lzar_Lneg_long_footer
ldrb w8, [x28]
ldrb w9, [x0]
cmp w8, w9
b.ne Lzar_Lneg_long_footer
cmp x5, x16
b.lo Lzar_Lneg_long
Lzar_Lneg_long_footer:
cmp x5, x16
b.lo Lzar_Lneg_main
b Lzar_Lneg_done
Lzar_Lneg_error:
mov x5, #0
Lzar_Lneg_done:
str w1, [x19]
mov x0, x5
ldp x19, x20, [sp]
ldp x21, x22, [sp, #16]
ldp x23, x24, [sp, #32]
ldp x25, x26, [sp, #48]
ldp x27, x28, [sp, #64]
add sp, sp, #80
ret
