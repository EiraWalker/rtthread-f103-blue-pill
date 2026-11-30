#ifndef RENODE_UNITY_CONFIG_H
#define RENODE_UNITY_CONFIG_H

#define UNITY_EXCLUDE_FLOAT
#define UNITY_EXCLUDE_DOUBLE
#define UNITY_EXCLUDE_SETJMP_H /* No process-exit or signal syscalls on Nano. */
#define UNITY_OUTPUT_CHAR(c) renode_unity_putc((char)(c))
#define UNITY_OUTPUT_CHAR_HEADER_DECLARATION renode_unity_putc(char c)

#endif
