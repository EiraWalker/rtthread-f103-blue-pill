#ifndef AHT20_TEST_FINSH_H
#define AHT20_TEST_FINSH_H

#define MSH_CMD_EXPORT(name, desc) int run_msh(int argc) { return name(argc, 0); }

#endif
