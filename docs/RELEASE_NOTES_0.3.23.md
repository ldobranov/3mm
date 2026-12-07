# Core 0.3.23

**Joining the Standalone pilot?** Use the [Debian 13 walkthrough](https://github.com/ldobranov/3mm/blob/v0.3.23/docs/INSTALLATION_GUIDE.md#standalone-pilot-latest-stable-core-to-a-monitor-quote).
It selects the latest stable Core. Obtain the separate Monitor 0.8.4 ZIP from
the organizer. Do not upload a Core archive into Extensions.

- **Public form, private staff screen (CAP10).** One application can now serve
  both. Public access is a separate choice in access review. An approval without
  that choice does not publish the form. Review it explicitly after upgrading.
- **Staff files (CAP11).** An application with a public form can request
  private file operations for staff. Uploading, reading and replacing files
  require the matching permissions. Visitors do not gain access to these files.
- **Email notifications (CAP12).** Applications can request an optional mail
  connector. In Extensions, configure Gmail with STARTTLS or another TLS SMTP
  service, a sender and one recipient. Saving does not send mail or authorize
  the application. Review the mail permission separately. The application
  cannot read the password or substitute another recipient.

**Before using email on an existing installation:** verify that the active
connector worker matches this Core build. An independently pinned HTTP-only
worker needs a separate update. The application must also implement the
[notification contract](https://github.com/ldobranov/3mm/blob/v0.3.23/docs/EXTENSION_PLATFORM_V2_PUBLIC_CONTRACTS.md#cap12--smtp-notifications).
This release does not migrate an existing external mailer. Use only one sender
per event. A successful result means acceptance by the SMTP server, not
delivery to the inbox. Do not resend automatically after an uncertain result.
