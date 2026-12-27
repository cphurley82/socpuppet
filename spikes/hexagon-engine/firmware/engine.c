/*
 * The engine's firmware: what runs on the Hexagon behind the card's tensor
 * engine contract. It sleeps until the doorbell rings, carries out the list
 * of tensor descriptors it was handed (regs/tensor_descriptor.rdl, the ones
 * the card's 🎭 stand-in engine takes), one after the other, and says on
 * the doorbell how it went, which interrupts the card's CPU.
 *
 * Bare metal, no C library, on the core's first hardware thread. A kernel
 * asked to share its work starts others, which end with it.
 */
#include <stdint.h>

#include <hexagon_protos.h>

#include "kernels.h"
#include "operations.h"
#include "socpuppet/regs/tensor_descriptor.h"

/* The doorbell's face to the core: spikes/npu/doorbell.h. */
#define DOORBELL 0xF1000000u
#define DOORBELL_DESCRIPTOR_LOW 0x0Cu
#define DOORBELL_PENDING 0x14u
#define DOORBELL_COMPLETE 0x18u
#define DOORBELL_COMPLETE_DONE 1u
#define DOORBELL_COMPLETE_ERROR 2u
/* The core's interrupt controller, the L2VIC: interrupt 1 is the kick. */
#define L2VIC 0xF2000000u
#define L2VIC_ENABLE_SET 0x200u
#define L2VIC_TYPE 0x280u
#define KICK 1u

struct descriptor {
  uint32_t operation;
  uint32_t operands;
  uint32_t result;
  uint32_t result_length;
  uint32_t operand[3];
  uint32_t operand_length[3];
  uint32_t parameter[4];
  uint32_t remote;
  uint32_t reserved;
};
_Static_assert(sizeof(struct descriptor) == TENSOR_DESCRIPTOR_SIZE,
               "a descriptor is what the register map says");

extern volatile uint32_t kicks;
void sleep_until_kicked(void);

static volatile uint32_t* at(uint32_t address) {
  return (volatile uint32_t*)address;
}

/* clang calls these for a loop that copies or clears. */
void* memcpy(void* to, const void* from, __SIZE_TYPE__ count) {
  volatile uint8_t* out = to;
  const uint8_t* in = from;
  while (count--) *out++ = *in++;
  return to;
}
void* memset(void* to, int value, __SIZE_TYPE__ count) {
  volatile uint8_t* out = to;
  while (count--) *out++ = (uint8_t)value;
  return to;
}

/* ---- Work shared among hardware threads. ------------------------------- */

static const struct descriptor* volatile shared_step;
static volatile uint32_t shared_threads;
static volatile uint32_t finished[MOST_THREADS];
/* Room for an operand laid out afresh, in the card's memory. */
#define SCRATCH 0x07000000u

static struct rows share_of(uint32_t thread, uint32_t threads, uint32_t rows) {
  /* Without a division: the core has none in hardware. Threads are 1, 2 or
   * 4, and the last takes what is left. */
  const uint32_t each = threads == 4   ? rows / 4
                        : threads == 2 ? rows / 2
                                       : rows;
  return (struct rows){
      .first = thread * each,
      .last = thread + 1 == threads ? rows : (thread + 1) * each};
}

static void work(const struct descriptor* step, uint32_t thread,
                 uint32_t threads) {
  const uint32_t m = step->parameter[0];
  const uint32_t k = step->parameter[1];
  const uint32_t n = step->parameter[2];
  const void* a = (const void*)step->operand[0];
  const void* b = (const void*)step->operand[1];
  void* c = (void*)step->result;
  const struct rows rows = share_of(thread, threads, m);
  const struct rows outputs = share_of(thread, threads, n);
  switch (step->operation) {
    case OPERATION_INT8_MATMUL_SCALAR:
      int8_matmul_scalar(a, b, c, k, n, rows);
      break;
    case OPERATION_INT8_MATMUL_HVX:
      int8_matmul_hvx(a, (const int8_t*)SCRATCH, c, k, n, rows);
      break;
    case OPERATION_FLOAT_MATMUL_SCALAR:
      float_matmul_scalar(a, b, c, k, n, rows);
      break;
    case OPERATION_MATMUL:
    case OPERATION_FLOAT_MATMUL_HVX_IEEE:
      float_matmul_hvx_ieee(a, b, c, k, n, rows);
      break;
    case OPERATION_FLOAT_MATMUL_HVX_QF32:
      float_matmul_hvx_qf32(a, b, c, k, n, rows);
      break;
    case OPERATION_LINEAR_SCALAR:
      float_linear_scalar(a, b, c, k, n, outputs, m);
      break;
    case OPERATION_LINEAR:
    case OPERATION_LINEAR_HVX_IEEE:
      float_linear_hvx_ieee(a, b, c, k, n, outputs, m);
      break;
    case OPERATION_LINEAR_HVX_QF32:
      float_linear_hvx_qf32(a, b, c, k, n, outputs, m);
      break;
    default:
      break;
  }
}

/* A thread other than the first: its share, and then it stops. */
static void help(uint32_t thread) {
  work(shared_step, thread, shared_threads);
  finished[thread] = 1;
  __asm__ volatile("stop(%0)" : : "r"(1u << thread));
}

static void share(const struct descriptor* step, uint32_t threads) {
  shared_step = step;
  shared_threads = threads;
  for (uint32_t thread = 1; thread < threads; ++thread) finished[thread] = 0;
  __asm__ volatile("syncht");
  if (threads > 1) {
    __asm__ volatile("start(%0)" : : "r"((1u << threads) - 2u));
  }
  work(step, 0, threads);
  for (uint32_t thread = 1; thread < threads; ++thread) {
    while (!finished[thread]) __asm__ volatile("pause(#255)");
  }
}

/* ---- One step, and a list of them. -------------------------------------- */

static uint32_t elementwise(const struct descriptor* step) {
  const uint32_t rows = step->parameter[0];
  const uint32_t columns = step->parameter[1];
  const uint32_t row_bytes = columns * 4;
  const int is_a_row = step->operand_length[1] == row_bytes;
  const float* a = (const float*)step->operand[0];
  float* c = (float*)step->result;
  for (uint32_t row = 0; row < rows; ++row) {
    const float* b =
        (const float*)step->operand[1] + (is_a_row ? 0 : row * columns);
    for (uint32_t column = 0; column < columns; ++column) {
      *c++ = step->operation == OPERATION_ADD ? *a + b[column] : *a * b[column];
      ++a;
    }
  }
  return 1;
}

static uint32_t carry_out(const struct descriptor* step) {
  if (step->operands > 3 || step->remote != 0) return 0;
  const uint32_t threads = step->parameter[3] ? step->parameter[3] : 1;
  switch (step->operation) {
    case OPERATION_WHO: {
      uint32_t* words = (uint32_t*)step->result;
      uint32_t revision;
      __asm__ volatile("%0 = rev" : "=r"(revision));
      words[WHO_REVISION] = revision;
      words[WHO_KICKS] = kicks;
      return 1;
    }
    case OPERATION_ADD:
    case OPERATION_MULTIPLY:
      return elementwise(step);
    case OPERATION_INT8_MATMUL_HVX:
      pack_int8((const int8_t*)step->operand[1], (int8_t*)SCRATCH,
                step->parameter[1], step->parameter[2]);
      break;
    case OPERATION_MATMUL:
    case OPERATION_LINEAR:
    case OPERATION_INT8_MATMUL_SCALAR:
    case OPERATION_FLOAT_MATMUL_SCALAR:
    case OPERATION_FLOAT_MATMUL_HVX_IEEE:
    case OPERATION_FLOAT_MATMUL_HVX_QF32:
    case OPERATION_LINEAR_SCALAR:
    case OPERATION_LINEAR_HVX_IEEE:
    case OPERATION_LINEAR_HVX_QF32:
      break;
    default:
      return 0;
  }
  if (threads > MOST_THREADS) return 0;
  share(step, threads);
  return 1;
}

static uint32_t carry_out_the_list(void) {
  const uint32_t head = *at(DOORBELL + DOORBELL_DESCRIPTOR_LOW);
  const uint32_t length = *at(head + LIST_LENGTH);
  const struct descriptor* step =
      (const struct descriptor*)*at(head + LIST_ADDRESS);
  for (uint32_t each = 0; each < length; ++each) {
    if (!carry_out(step + each)) return DOORBELL_COMPLETE_ERROR;
  }
  return DOORBELL_COMPLETE_DONE;
}

void crashed(uint32_t ssr, uint32_t elr) {
  /* Where a debugger, or the bench, finds what happened. */
  *at(SCRATCH - 8) = ssr;
  *at(SCRATCH - 4) = elr;
  *at(DOORBELL + DOORBELL_COMPLETE) = DOORBELL_COMPLETE_ERROR;
}

static void serve(void) {
  /* Interrupts on for the whole core (SYSCFG.GIE), HVX in 128-byte vectors
   * (SYSCFG.V2X, the only length there is from v68 on), and the kick's
   * interrupt edge-triggered in the L2VIC, which switches it off as it
   * delivers it. */
  uint32_t syscfg;
  __asm__ volatile("%0 = syscfg" : "=r"(syscfg));
  __asm__ volatile("syscfg = %0\nisync"
                   :
                   : "r"(syscfg | (1u << 4) | (1u << 7)));
  *at(L2VIC + L2VIC_TYPE) = 1u << KICK;
  for (;;) {
    *at(L2VIC + L2VIC_ENABLE_SET) = 1u << KICK;
    while (*at(DOORBELL + DOORBELL_PENDING) == 0) sleep_until_kicked();
    *at(DOORBELL + DOORBELL_COMPLETE) = carry_out_the_list();
  }
}

void thread_main(void) {
  uint32_t thread;
  __asm__ volatile("%0 = htid" : "=r"(thread));
  thread &= 7u;
  if (thread == 0) serve();
  help(thread);
}
