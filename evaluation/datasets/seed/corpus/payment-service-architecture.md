# Payment Service Architecture

> Seed evaluation fixture. Northwind Logistics is a fictional company; this document exists only to
> smoke-test the SmartDocs retrieval evaluation pipeline.

Owner: Payments Platform team. Status: approved. Related decisions: ADR-011, ADR-014, ADR-019.

## Overview

The payment service accepts card and bank-transfer payments for shipments booked through the
customer portal and the partner API. It is composed of four components: the API gateway, the
payment orchestrator, the ledger service and the provider adapters. Each component is deployed
independently and owns its own data.

## Components

The API gateway terminates TLS, authenticates partners with OAuth 2.0 client credentials and
applies rate limits of 50 requests per second per partner.

The payment orchestrator drives each payment through its states: created, authorized, captured,
settled, refunded or failed. It never calls a payment provider directly; it sends commands to the
provider adapters and reacts to their events.

The ledger service is the system of record for money movements. It stores double-entry journal
records in a PostgreSQL cluster in the eu-west-1 region, and every journal entry is immutable once
written: corrections are made with compensating entries, never with updates.

Provider adapters translate between the orchestrator and external payment providers. There is one
adapter per provider, so a provider can be replaced without changing the orchestrator.

## Idempotency and retries

Every request that creates or changes a payment must carry an idempotency key. The orchestrator
stores idempotency keys for 72 hours; a repeated request with the same key within that window
returns the original response instead of charging the customer twice. Calls to providers are
retried up to 3 times with exponential backoff starting at 200 milliseconds.

## Architecture decisions

ADR-011 chose PostgreSQL over a document database for the ledger because double-entry accounting
needs multi-row transactions.

ADR-014 decided that events are published through a transactional outbox: the orchestrator writes
each event to an outbox table in the same database transaction as the state change, and a relay
publishes the outbox rows to the message broker. This guarantees that no event is lost or
published for a change that was rolled back.

ADR-019 decided that card data never enters Northwind systems; providers tokenize cards in the
browser, and only tokens are stored.

## Failure modes

If the message broker is unavailable, outbox rows accumulate and are published once it recovers;
payments continue to be accepted. If the ledger database is unavailable, the orchestrator stops
capturing payments and declares a SEV1 incident through the on-call rotation, because captures
without ledger entries would leave the books inconsistent.

## Data residency

All payment data of European customers is stored and processed in the eu-west-1 region. Backups
are encrypted and replicated to a second availability zone in the same region.
