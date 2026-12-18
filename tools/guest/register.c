// 🐧 Reads or writes one 32-bit register of a PCI function's first BAR,
// from the guest's shell, as busybox's devmem would if the guest's busybox
// had it: tools/guest/init uses it on each accelerator card.
//
//   register FUNCTION OFFSET          prints the register, as 0x%08x
//   register FUNCTION OFFSET VALUE    writes VALUE to it
//
// FUNCTION is the function's name in /sys/bus/pci/devices, such as
// 0000:00:01.0, and OFFSET and VALUE are numbers as C writes them. The BAR
// is reached by mapping its file in sysfs, resource0: Linux reads and
// writes a memory BAR only through a mapping.

#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>

int main(int argc, char** argv) {
  if (argc != 3 && argc != 4) {
    fprintf(stderr, "usage: register FUNCTION OFFSET [VALUE]\n");
    return 2;
  }
  char path[256];
  snprintf(path, sizeof path, "/sys/bus/pci/devices/%s/resource0", argv[1]);
  const unsigned long offset = strtoul(argv[2], NULL, 0);
  const long page = sysconf(_SC_PAGESIZE);
  const int file = open(path, O_RDWR | O_SYNC);
  if (file < 0) {
    perror(path);
    return 1;
  }
  const unsigned long start = offset & ~(unsigned long)(page - 1);
  volatile uint8_t* mapped = mmap(NULL, (size_t)page, PROT_READ | PROT_WRITE,
                                  MAP_SHARED, file, (off_t)start);
  if (mapped == MAP_FAILED) {
    perror(path);
    return 1;
  }
  volatile uint32_t* reg = (volatile uint32_t*)(mapped + (offset - start));
  if (argc == 4) {
    *reg = (uint32_t)strtoul(argv[3], NULL, 0);
  } else {
    printf("0x%08x\n", *reg);
  }
  return 0;
}
