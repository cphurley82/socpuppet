// Goes where nothing answers, with a store, a load or a call, as the
// letterbox says, and then tells the probe that it carried on. The
// letterbox also says whether to switch the MMU on first, with nothing
// mapped but what the program uses. If it faults, it tells the probe the
// cause, and the address, and then, if the letterbox says so, goes there
// again.

#include "dsp.h"
#include "scene.h"

#define PAGE_4K 0u
#define PAGE_64K 2u
#define TLB_ENTRIES 128u
#define SYSCFG_MMU_ON (1u << 0)

// Writes entry `index` of the TLB, the core's list of the pages there are.
static void write_tlb(uint32_t index, uint32_t high, uint32_t low) {
  const uint64_t entry = ((uint64_t)high << 32) | low;
  __asm__ volatile("tlbw(%0, %1)" : : "r"(entry), "r"(index));
}

// Maps the page of 4 KiB x 4^`size` at `address` to itself, for loads,
// stores and instructions.
static void map(uint32_t index, uint32_t address, uint32_t size) {
  const uint32_t page = address >> 12;
  const uint32_t valid_in_every_address_space = 0xC0000000u;
  const uint32_t all_permissions = 0xF0000000u;
  // The size is where the lowest bit set is, below the page's number.
  write_tlb(index, valid_in_every_address_space | page,
            all_permissions | (page << 1) | (1u << size));
}

static void switch_the_mmu_on(void) {
  uint32_t syscfg;
  for (uint32_t index = 0; index < TLB_ENTRIES; ++index) {
    write_tlb(index, 0, 0);
  }
  map(0, kSceneRam, PAGE_64K);
  map(1, kSceneProbe, PAGE_4K);
  __asm__ volatile("%0 = syscfg" : "=r"(syscfg));
  syscfg |= SYSCFG_MMU_ON;
  __asm__ volatile("syscfg = %0\n\tisync" : : "r"(syscfg));
}

void dsp_main(void) {
  volatile uint32_t* letterbox = (volatile uint32_t*)kSceneLetterbox;
  volatile uint32_t* nowhere = (volatile uint32_t*)kSceneNowhere;
  const uint32_t how = letterbox[0];
  if (letterbox[1]) switch_the_mmu_on();
  if (how == kSceneStore) {
    *nowhere = 1;
  } else if (how == kSceneLoad) {
    (void)*nowhere;
  } else {
    ((void (*)(void))kSceneNowhere)();
  }
  *(volatile uint32_t*)kSceneProbe = kSceneCarriedOn;
}

void dsp_fault(uint32_t cause, uint32_t at, uint32_t address) {
  volatile uint32_t* probe = (volatile uint32_t*)kSceneProbe;
  (void)at;
  *probe = cause;
  *probe = address;
  if (((volatile uint32_t*)kSceneLetterbox)[2]) {
    *(volatile uint32_t*)kSceneNowhere = 2;
  }
}
