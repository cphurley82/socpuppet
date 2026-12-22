#include "socpuppet/core/scale_up_switch_logic.h"

#include <optional>

#include "socpuppet/core/little_endian.h"

namespace socpuppet {

bool ScaleUpSwitchLogic::ReadRegister(std::uint64_t offset,
                                      std::span<std::uint8_t> out) const {
  if (out.size() != sizeof(std::uint32_t)) return false;
  const std::optional<std::uint32_t> value =
      ScaleUpRouting::ReadRegister(offset);
  if (!value) return false;
  StoreLittleEndian(*value, out);
  return true;
}

bool ScaleUpSwitchLogic::WriteRegister(std::uint64_t offset,
                                       std::span<const std::uint8_t> in) {
  return in.size() == sizeof(std::uint32_t) &&
         ScaleUpRouting::WriteRegister(offset,
                                       LoadLittleEndian<std::uint32_t>(in));
}

}  // namespace socpuppet
