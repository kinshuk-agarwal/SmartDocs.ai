# Northbeam Logistics Platform Architecture

Northbeam Logistics is a fictional freight company. This document describes the services behind its customer-facing shipping platform and how they fit together.

## Overview

The platform lets business customers book shipments, follow them on a map and pay invoices online. It is made of six core services, two data stores and one event backbone, all hosted in the EU-West region with a warm standby in EU-North.

## Core services

The Customer Portal is the web application customers use to book and follow shipments. The Customer Portal depends on the Order Service to create and view shipments.

The Order Service validates bookings, assigns shipment numbers and calculates the quoted price. The Order Service stores orders in the Orders Database.

The Route Optimization Engine plans truck routes for confirmed orders. It recalculates every active route every 15 minutes using live traffic data from the MapGrid Routing API.

The Shipment Tracking API receives GPS positions from carrier telematics units and serves the live map in the Customer Portal. The Shipment Tracking API writes location updates to the Tracking Datastore. The Shipment Tracking API does not depend on the Billing Service.

The Billing Service creates invoices when a shipment is delivered. The Billing Service integrates with the Payment Gateway to capture card payments. Invoices are exported nightly to the accounting system.

The Notification Service sends booking confirmations and delivery alerts by e-mail and SMS.

## Data stores

The Orders Database is a PostgreSQL 16 cluster with one primary and two synchronous replicas. Its recovery point objective (RPO) is 5 minutes.

The Tracking Datastore is a time-series store that keeps raw GPS positions. It is sized for 18 months of growth at current volumes.

## Event-driven design (ADR-014)

ADR-014 (accepted in March 2025) adopted an event-driven design: services exchange order events through the Event Broker instead of calling each other synchronously. The decision was taken because synchronous calls between the Order Service and the Route Optimization Engine caused cascading timeouts during the 2024 peak season.

The Order Service publishes order events to the Event Broker. The Route Optimization Engine reads order events from the Event Broker. The Event Broker is a three-node Apache Kafka cluster with a seven-day retention period.

## Resilience

Every core service runs at least three instances across two availability zones. The Customer Portal degrades gracefully: if the Shipment Tracking API is slow, the map shows the last known position with a timestamp instead of failing.

## Ownership

The Revenue Systems Team manages the Billing Service. The Customer Success Team owns the content and wording of all customer notifications.
