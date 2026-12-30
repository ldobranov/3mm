# Core 0.3.25

This update restores language support for applications that use the shared
UI and presentation APIs. On 0.3.24, opening one of these applications
could show the navigation bar but leave the page blank.

- Applications can read the enabled languages and request translations
  for their own messages. Missing translations fall back to English.
- The shared multilingual field preserves existing text when a language
  is disabled and displays it again when the language is re-enabled.
- English is always available. Additional languages come from explicitly
  enabled data packages. Bundling a language does not activate it.

This is a Core update. It does not replace applications or require their
data to be reset.
