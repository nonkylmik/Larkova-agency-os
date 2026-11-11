# Integration contracts

> Status: **reserved (M2b / M5).**

Will define the provider-neutral interfaces and data schemas for external systems: AI model
providers (M2b) and advertising/analytics platforms (M5). Concrete adapters live in the
backend (`app/ai/providers`, `app/modules/integrations`); every adapter will have a fake
implementation for tests and local development.
