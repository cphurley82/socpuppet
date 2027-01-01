#ifndef SOCPUPPET_CORE_ACCELERATOR_FRONTEND_LOGIC_H_
#define SOCPUPPET_CORE_ACCELERATOR_FRONTEND_LOGIC_H_

#include <array>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
#include <utility>
#include <vector>

#include "socpuppet/core/interrupt_requests.h"
#include "socpuppet/core/telemetry_page.h"
#include "socpuppet/regs/accelerator_frontend.h"
#include "socpuppet/regs/accelerator_rings.h"

namespace socpuppet {

// What the frontend of socpuppet's accelerator card does, with no
// simulator attached. It is the hardware between the host and the card's
// firmware, and it is mostly registers: the host's request ring and
// response ring are in the host's memory, and the firmware reads and
// writes them itself, by DMA. What the frontend keeps is where they are,
// the head and the tail of each, and who must be told when one moves.
//
// It has two register blocks. The host's (regs/accelerator_rings.rdl) is
// behind the card's PCIe function. The other (regs/accelerator_frontend.rdl)
// is for the card's own CPU.
//
// A card has one pair of rings, its control channel, and as many more as the
// board gave it data channels: one for each of several users of the card,
// with registers of its own on each side.
//
// It asks for the host's attention when the firmware moves a response
// ring's tail on from its head: when the ring goes from empty to not empty,
// and not for every response, as Linux's `qaic` driver expects of
// Qualcomm's cards. Each channel has a vector of its own for it, vector n
// for channel n, and the control channel is channel 0. The host's write of
// the head is the acknowledgement, so a host reads the tail again after
// writing it: a response written while the head lagged behind raises
// nothing.
//
// It also carries the boot of a card that has no flash and boots from its
// host. The boot registers are at the same offsets in both blocks, and
// what the card does in its boot interrupts the host on vector 0, if the
// host asked for that. The frontend moves none of a boot's bytes
// and judges none of them: the card's ROM and loader do.
//
// On a card that reports its errors there is one ring more, the event ring,
// with a record of each error, written by the firmware as responses are, and
// an interrupt line of its own. The frontend counts them, by source and
// severity, as the firmware reports each: the host reads the counts with no
// help from the firmware (docs/models/card-errors.md). An error the card cannot
// go on from, or its watchdog's bite, ends its life: the frontend then answers
// for it, and hears nothing more its CPU says, until the host resets the card.
//
// A card with sensors has a second page of registers after each block, the
// telemetry page (TelemetryPage), where the firmware writes what they say.
//
// It also holds the card's straps: what the board says of this card, for
// its firmware or its host to read. 🎓 A real card's firmware learns them
// from fuses and pins set when the card is made.
class AcceleratorFrontendLogic : private InterruptRequests {
 public:
  // The most data channels the register blocks have room for.
  static constexpr std::uint32_t kMostChannels =
      ACCELERATOR_RINGS_CHANNEL_COUNT;
  // The most engines the CPU's `CONTROL` has the bits to say.
  static constexpr std::uint32_t kMostEngines =
      ACCELERATOR_FRONTEND_CONTROL_ENGINES_MASK >>
      ACCELERATOR_FRONTEND_CONTROL_ENGINES_SHIFT;

  // What the board says of the card.
  struct Straps {
    // No other card on the host has it.
    std::uint32_t serial_number = 0;
    // How many bytes of memory the card has.
    std::uint32_t memory_size = 0;
    // Where the host finds the registers of the card's scale-up forwarder,
    // from the start of its first BAR: 0 for a card with none.
    std::uint32_t forwarder_offset = 0;
    // Whether the card has no flash to boot from, and its host boots it.
    bool boots_from_host = false;
    // How many data channels the card has, beside its control channel.
    std::uint32_t channels = 0;
    // Whether the card reports its errors: it counts them, and tells its
    // host of them.
    bool reports_errors = false;
    // How many tensor engines the card has: 0 if the board does not say.
    std::uint32_t engines = 0;
    // Whether the card has sensors, and a telemetry page for what they say.
    bool has_telemetry = false;
  };

  AcceleratorFrontendLogic() = default;
  explicit AcceleratorFrontendLogic(Straps straps);

  // Reads and writes of the host's register block. Each returns false, and
  // touches nothing, if the access is refused.
  bool ReadHostRegister(std::uint64_t offset,
                        std::span<std::uint8_t> out) const;
  bool WriteHostRegister(std::uint64_t offset,
                         std::span<const std::uint8_t> in);

  // Reads and writes of the register block of the card's own CPU.
  bool ReadCpuRegister(std::uint64_t offset, std::span<std::uint8_t> out) const;
  bool WriteCpuRegister(std::uint64_t offset, std::span<const std::uint8_t> in);

  // Whether the frontend is asking for its own CPU's attention.
  bool CpuInterrupting() const { return ChannelsInterruptingTheCpu() != 0; }

  // What the frontend asks of the host on its interrupt vectors.
  InterruptRequests& HostInterrupts() { return *this; }

  // The watchdog of the card's CPU has bitten: its firmware hung. On a card
  // that reports its errors that is one it cannot go on from.
  void TheWatchdogBit();

  // Whether the host has asked for the card to be reset since this was
  // last asked. The frontend has already reset itself; the rest of the
  // card is the shell's to reset.
  bool TakeResetAsked() { return std::exchange(reset_asked_, false); }

 private:
  // One of the host's rings: where it is, how many slots it has, and the
  // slot at each end.
  struct Ring {
    std::uint64_t base = 0;
    std::uint32_t slots = 0;
    std::uint32_t head = 0;
    std::uint32_t tail = 0;
  };

  // A pair of rings, one of requests and one of responses, and what each
  // side has said of it.
  struct Channel {
    // Reads and writes of the registers a channel has on each side: where
    // its rings are, their heads and tails, and what the host has done.
    // Nothing, or false, if there is none at `offset`.
    std::optional<std::uint32_t> ReadHostRegister(std::uint64_t offset) const;
    bool WriteHostRegister(std::uint64_t offset, std::uint32_t value);
    std::optional<std::uint32_t> ReadCpuRegister(std::uint64_t offset) const;
    bool WriteCpuRegister(std::uint64_t offset, std::uint32_t value);

    // The host enables the channel, with both its rings empty, or disables
    // it. The CPU is told of either.
    void Enable();
    void Disable();

    // Whether the channel is asking for the CPU's attention.
    bool CpuInterrupting() const { return (events & interrupt_enable) != 0; }

    // Whether the host has disabled the channel and the firmware has not yet
    // acknowledged it, which it does once it holds nothing from before.
    bool IsReleasing() const;
    // Whether the host has the channel enabled and the firmware has let go
    // of what it held before, so that what the firmware says of the rings is
    // said of these ones.
    bool HeldForTheHost() const;

    Ring requests;
    Ring responses;
    // Whether the host has it enabled.
    bool enabled = false;
    // Whether the firmware has said it takes requests from it.
    bool ready = false;
    // What the host has done that the CPU has not yet acknowledged, as the
    // CPU's status register's bits.
    std::uint32_t events = 0;
    // Which of those interrupt the CPU.
    std::uint32_t interrupt_enable = 0;
    // Whether the response ring has gone from empty to not since the host
    // last moved its head.
    bool asking = false;
    // Whether an acknowledgement of the host's has quieted the vector, which
    // may not rise again until the host has had the chance to see it fall.
    bool quieted = false;
    // The ID of the last of the runs the host wants stopped.
    std::uint32_t abort = 0;
    // Whether the card may write a crash dump behind the ring of responses.
    // Only the event ring ever has such room.
    bool has_dump_room = false;
  };

  // The pair of rings every card has, and the pairs that this one has beside
  // it.
  Channel& Control() { return channels_.front(); }
  const Channel& Control() const { return channels_.front(); }
  // Every channel that goes when the card is disabled: the data channels, and
  // the event ring.
  std::span<Channel> OtherChannels() { return std::span(channels_).subspan(1); }

  // The event ring's number among the channels, which is its interrupt line's
  // among the frontend's: after the last data channel's. Only on a card that
  // reports its errors.
  std::size_t EventRingNumber() const {
    return 1 + std::size_t{straps_.channels};
  }
  Channel& EventRing() { return channels_[EventRingNumber()]; }
  const Channel& EventRing() const { return channels_[EventRingNumber()]; }
  // Which of a channel's registers the event ring's at `offset` is, on each
  // side: it is a channel with no requests, and its registers are not where a
  // channel's are. Nothing if there is none at `offset`.
  std::optional<std::uint64_t> HostsEventRegister(std::uint64_t offset) const;
  std::optional<std::uint64_t> CpusEventRegister(std::uint64_t offset) const;

  // Which data channel has its registers at `offset` of either block. Nothing
  // if the card has none there.
  std::optional<std::size_t> DataChannelAt(std::uint64_t offset) const;

  // Which channels are asking for the CPU's attention, as INTERRUPTING has
  // them: bit n for channel n, bit 0 for the control channel, and a bit for
  // the event ring.
  std::uint32_t ChannelsInterruptingTheCpu() const;

  // InterruptRequests, for the host's lines: line 0 is the control channel's
  // and the boot's, line n is data channel n's, and the event ring's is
  // after those.
  bool Interrupting(std::size_t vector) const override;
  bool Quieted() const override;
  void Rearm() override;

  // Where the host has the telemetry page, and 0 on a card with none.
  std::uint32_t TelemetryOffset() const;

  // What a word of the telemetry page reads as, `offset` from the page's start.
  // Nothing if there is none, as on a card with no page.
  std::optional<std::uint32_t> ReadTelemetry(std::uint64_t offset) const;

  // What a register that both blocks have, one of the boot's, reads as.
  // Nothing if there is none at `offset`.
  std::optional<std::uint32_t> ReadBootRegister(std::uint64_t offset) const;

  // Reads and writes of the card's own registers, on each side: any but a
  // data channel's. Nothing, or false, if there is none at `offset`.
  std::optional<std::uint32_t> ReadCardsHostRegister(
      std::uint64_t offset) const;
  bool WriteCardsHostRegister(std::uint64_t offset, std::uint32_t value);
  std::optional<std::uint32_t> ReadCardsCpuRegister(std::uint64_t offset) const;
  bool WriteCardsCpuRegister(std::uint64_t offset, std::uint32_t value);
  // The host asks for the card, or for one of its other channels, to be
  // enabled or disabled.
  void SetCardEnabled(bool enable);
  void SetChannelEnabled(Channel& channel, bool enable);
  // The host offers the card's ROM a loader of `length` bytes.
  void OfferLoader(std::uint32_t length);
  // The host answers what the card's loader asked.
  void AnswerLoader(std::uint32_t answer);

  // How many errors of one source there have been, by severity: the register
  // of the severity numbered n is n - 1 words from the first.
  using Counts = std::array<std::uint32_t, 3>;

  // What a register about the card's errors that both blocks have reads as.
  // Nothing if there is none at `offset`, as on a card that reports none.
  std::optional<std::uint32_t> ReadErrorRegister(std::uint64_t offset) const;
  // Counts an error the firmware reports, as REPORT takes it. False if there
  // is no such source or severity.
  bool ReportError(std::uint32_t report);
  // Counts an error, and ends the card's life if it is a fatal one.
  void Count(std::uint32_t source, std::uint32_t severity);
  // Whether the card has had an error it cannot go on from.
  bool HasDied() const { return fatal_ != ACCELERATOR_RINGS_FATAL_NONE; }

  // What the board says of the card, set when it is made.
  Straps straps_;
  // The card's channels, by number: the control channel is channel 0, and
  // its data channels follow. The event ring is after them, on a card that
  // reports its errors: a channel whose responses are its records.
  std::vector<Channel> channels_{Channel()};
  bool reset_asked_ = false;
  // What the card's sensors say, on a card that has them.
  std::optional<TelemetryPage> telemetry_;

  // How far the card has got in its boot, as its register has it.
  std::uint32_t boot_stage_ = ACCELERATOR_RINGS_BOOT_STAGE_BOOTS_ITSELF;
  // What the card has done in its boot that the host has not yet
  // acknowledged, as the host's boot status register's bits.
  std::uint32_t boot_events_ = 0;
  // Which of those interrupt the host.
  std::uint32_t boot_interrupt_enable_ = 0;
  // The loader the host offers the card's ROM: where it is in the host's
  // memory, how long it is, and what the ROM made of it.
  std::uint64_t loader_address_ = 0;
  std::uint32_t loader_length_ = 0;
  std::uint32_t loader_result_ = ACCELERATOR_RINGS_LOADER_RESULT_NONE;
  // What the card's loader asks of the host, and which piece of which
  // image it is about, or what became of that image.
  std::uint32_t image_ask_ = ACCELERATOR_RINGS_IMAGE_ASK_NOTHING;
  std::uint32_t image_number_ = 0;
  std::uint32_t image_offset_ = 0;
  std::uint32_t image_length_ = 0;
  std::uint32_t image_result_ = ACCELERATOR_RINGS_IMAGE_RESULT_NONE;
  // The host's answer, and where in its memory the piece is.
  std::uint64_t image_address_ = 0;
  std::uint32_t image_answer_ = ACCELERATOR_RINGS_IMAGE_ANSWER_NONE;
  // Where in the host's memory the card's boot log goes, how much room is
  // there, and how much of it the card has written.
  std::uint64_t boot_log_address_ = 0;
  std::uint32_t boot_log_size_ = 0;
  std::uint32_t boot_log_length_ = 0;

  // The card's errors since power-on or a reset: how many of each source,
  // from the source numbered 1, and how many in all.
  std::array<Counts, ACCELERATOR_RINGS_ERRORS_COUNT> errors_{};
  std::uint32_t error_sequence_ = 0;
  // Where the error was that the CPU is about to report, or that the card
  // died of; and what it died of, as its register has it.
  std::uint32_t error_where_ = 0;
  std::uint32_t fatal_ = ACCELERATOR_RINGS_FATAL_NONE;
  // Whether the card has died since the host last wrote the event ring's
  // head.
  bool died_unseen_ = false;
  // Whether the firmware has declared an error that the card cannot go on
  // from, and has not yet said that it wrote a record of it, or could not.
  bool last_record_due_ = false;
  // How many errors have no record: the firmware says of each, but for a
  // bite of its watchdog.
  std::uint32_t events_lost_ = 0;
};

}  // namespace socpuppet

#endif  // SOCPUPPET_CORE_ACCELERATOR_FRONTEND_LOGIC_H_
