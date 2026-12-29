# Core 0.3.24

This release adds platform support for managing approved services and
routes. The Gateway application is distributed separately. Updating Core
does not install the application or publish a route.

- **Service administration.** Reviewed administrator screens can request
  an inventory of services and listening ports. Discovery grants no control.
  Core handles credential entry and limits changes to approved services.
- **Routes and destinations.** An administrator can switch one hostname
  between an application's public path, a local HTTP service and a device
  on the LAN. Registering a destination and allowing network access are
  separate from publishing it. Publishing does not create DNS records,
  issue certificates or open tunnels.
- **Recovery.** Verify a temporary route change independently and confirm
  within 90 seconds. Otherwise Core attempts to restore the previous state.
  If restoration cannot be verified, inspect the device before proceeding.

**Installation and upgrades:** a fresh Full installation prepares a slot
for the first publisher. Existing installations must review their publisher
configuration separately. Do not overwrite an existing operator-managed
service. See the [publisher contract and setup requirements](https://github.com/ldobranov/3mm/blob/v0.3.24/docs/EXTENSION_PLATFORM_V2_PUBLIC_CONTRACTS.md#cap27-delegated-domain-publishing).
