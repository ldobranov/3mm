# Core 0.3.22

**Joining the Standalone pilot?** Start with the [clean Debian 13 walkthrough](https://github.com/ldobranov/3mm/blob/v0.3.22/docs/INSTALLATION_GUIDE.md#standalone-pilot-latest-stable-core-to-a-monitor-quote).
It selects the latest stable Core. Get the separate Monitor 0.8.4 ZIP from the
organizer; do not upload a Core release archive into Extensions.

- An administrator can review an exact package proposed by a configured source
  (such as a Store) and explicitly add it to Extensions. Adding saves the reviewed
  archive; it does not build an interface, start the application or grant access.
- An application's connections can be configured before its first start. If its
  interface needs preparation, the panel offers that step before access review.
  The administrator sees the destination and chooses permissions before approving
  startup. Changing a running connection requires fresh approval.

The Store-to-start flow was tested on isolated Debian installations. For the
independent Monitor pilot, success means seeing a new Coinbase BTC/USD quote
with only Coinbase and `monitor_configure` approved. Report the selected Core
tag, price and observation time, or the first step that needed help.
