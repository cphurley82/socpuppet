#include "socpuppet/core/scale_up_switch_logic.h"

#include <optional>

#include "socpuppet/core/little_endian.h"

namespace socpuppet {

bool ScaleUpSwitchLogic::ReadRegister(std::uint64_t offset,
                                      std::span<std::uint8_t> out) const {
  if (out.size() != sizeof(std::uint32_t)) return false;
  const std::optional<std::uint32_t> value =
      offset == SCALE_UP_SWITCH_READY
          ? std::optional{ready_ ? SCALE_UP_SWITCH_READY_READY : 0U}
          : ScaleUpRouting::ReadRegister(offset);
  if (!value) return false;
  StoreLittleEndian(*value, out);
  return true;
}

bool ScaleUpSwitchLogic::WriteRegister(std::uint64_t offset,
                                       std::span<const std::uint8_t> in) {
  if (in.size() != sizeof(std::uint32_t)) return false;
  const auto value = LoadLittleEndian<std::uint32_t>(in);
  if (offset == SCALE_UP_SWITCH_READY) {
    ready_ = (value & SCALE_UP_SWITCH_READY_READY) != 0;
    return true;
  }
  return ScaleUpRouting::WriteRegister(offset, value);
}

}  // namespace socpuppet
