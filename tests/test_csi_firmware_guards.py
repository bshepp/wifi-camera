"""Guards on the firmware's source that need no board."""
import re
import sys
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

DRIVER = REPO / "csi_rig" / "firmware" / "components" / "esp_driver_usb_serial_jtag" / "src" / "usb_serial_jtag.c"


# The project's copy of the USB Serial/JTAG driver sends at most 63 bytes a packet, so Windows cannot lose part of a
# transfer when it stops reading (csi_rig/firmware/TOOLCHAIN.md). The stall test is the only hardware witness of
# that, and it skips on a board that has not been freshly plugged in, so an ESP-IDF upgrade that replaced the copy
# with the vendor's file would pass the hardware suite. This test fails then.
def test_the_usb_driver_copy_still_limits_a_packet_to_63_bytes():
    src = DRIVER.read_text(encoding="utf-8")
    assert re.search(r"^#define\s+CSI_RIG_TX_PACKET_MAX\s+\(USB_SER_JTAG_ENDP_SIZE\s*-\s*1\)\s*(//.*)?$", src,
                     re.MULTILINE), "CSI_RIG_TX_PACKET_MAX is not defined as (USB_SER_JTAG_ENDP_SIZE - 1)"
    assert re.search(r"^#define\s+USB_SER_JTAG_ENDP_SIZE\s+\(64\)", src, re.MULTILINE)
    call = re.search(r"xRingbufferReceiveUpToFromISR\s*\(([^;]*)\)\s*;", src)
    assert call, "the ISR no longer calls xRingbufferReceiveUpToFromISR"
    args = [a.strip() for a in call.group(1).split(",")]
    assert args[-1] == "CSI_RIG_TX_PACKET_MAX", f"the size argument of the ISR's ring read is {args[-1]!r}"
    assert len(re.findall(r"CSI_RIG CHANGE", src)) == 2, "both CSI_RIG CHANGE marks must be there"
