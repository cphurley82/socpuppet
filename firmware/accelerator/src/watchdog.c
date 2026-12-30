/*
 * The card's watchdog, which ends the card if this firmware hangs.
 *
 * A watchdog is a counter that firmware has to keep setting back to zero,
 * which is called feeding it. When it runs out the card's hardware takes the
 * firmware for dead, and tells the host: a FATAL error, with no record, since
 * nobody is left to write one.
 *
 * Whoever feeds it promises that the firmware still does its work. So a timer's
 * interrupt does not, which would tick on while the loop that answers requests
 * is stuck. That loop does, each time round, and so does the one piece of work
 * in it that may take longer than the watchdog waits, as long as it gets on:
 * the loading of a big program. A run that waits for another card is no such
 * piece, as the loop does not wait for it.
 *
 * Only a card that reports its errors has it on.
 */

#include <zephyr/drivers/watchdog.h>
#include <zephyr/kernel.h>

#include "card.h"

static const struct device *const watchdog = DEVICE_DT_GET_ONE(sifive_wdt);
static bool is_on;

void watchdog_start(void)
{
	const struct wdt_timeout_cfg timeout = {
		.window.max = WATCHDOG_WAITS_MS,
		.flags = WDT_FLAG_RESET_SOC,
	};

	/* Fed before it is told how long to wait: the host's reset of the card
	 * does not reach it, so it may have been counting since before that, and
	 * would run out at once. */
	if (wdt_feed(watchdog, 0) != 0 || wdt_install_timeout(watchdog, &timeout) != 0 ||
	    wdt_setup(watchdog, 0) != 0) {
		k_panic();
	}
	is_on = true;
}

void watchdog_feed(void)
{
	if (is_on) {
		(void)wdt_feed(watchdog, 0);
	}
}

void watchdog_stop(void)
{
	/* The driver leaves it counting, with the longest period there is: 18
	 * hours. */
	(void)wdt_disable(watchdog);
}
