/*
 * The operations the spike's firmware knows, by the number a tensor
 * descriptor names: two of the tensor engine's own standard ones, and the
 * spike's, which name the unit that does the arithmetic. Read by the
 * firmware's C and the bench's C++.
 */
#ifndef SPIKES_HEXAGON_ENGINE_OPERATIONS_H_
#define SPIKES_HEXAGON_ENGINE_OPERATIONS_H_

/* socpuppet.tensor_operations' numbers, done on HVX in IEEE floats. */
#define OPERATION_MATMUL 1
#define OPERATION_ADD 2
#define OPERATION_MULTIPLY 8
#define OPERATION_LINEAR 9

/* The spike's. Parameters are (m, k, n), and the fourth how many hardware
 * threads share the work. */
#define OPERATION_INT8_MATMUL_SCALAR 0x5001
#define OPERATION_INT8_MATMUL_HVX 0x5002
#define OPERATION_FLOAT_MATMUL_SCALAR 0x5003
#define OPERATION_FLOAT_MATMUL_HVX_IEEE 0x5004
#define OPERATION_FLOAT_MATMUL_HVX_QF32 0x5005
#define OPERATION_LINEAR_SCALAR 0x5006
#define OPERATION_LINEAR_HVX_IEEE 0x5007
#define OPERATION_LINEAR_HVX_QF32 0x5008
/* The result is what the core says of itself: words, WHO_... each. */
#define OPERATION_WHO 0x5009
#define WHO_REVISION 0
#define WHO_KICKS 1
#define WHO_WORDS 2

/* What the doorbell's descriptor address points at: how many descriptors,
 * then where the list of them is. */
#define LIST_LENGTH 0x0
#define LIST_ADDRESS 0x4

/* The most hardware threads a kernel is shared among. */
#define MOST_THREADS 4

#endif  // SPIKES_HEXAGON_ENGINE_OPERATIONS_H_
