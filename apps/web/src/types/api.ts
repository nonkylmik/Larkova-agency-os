/**
 * Convenience aliases over the GENERATED API contract (src/generated/api.ts).
 * Never hand-write API shapes here: regenerate with `npm run generate:api`.
 */
import type { components } from "@/generated/api";

type Schemas = components["schemas"];

export type HealthResponse = Schemas["HealthResponse"];
export type ReadinessResponse = Schemas["ReadinessResponse"];
export type CheckStatus = ReadinessResponse["checks"]["database"];
export type SystemInfoResponse = Schemas["SystemInfoResponse"];
export type ApiErrorEnvelope = Schemas["ErrorEnvelope"];

export type SessionResponse = Schemas["SessionResponse"];
export type ClientSummary = Schemas["ClientSummary"];
export type ClientDetail = Schemas["ClientDetail"];
export type BrandProfile = Schemas["BrandProfile"];
export type BrandProfileBody = Schemas["BrandProfileBody"];
export type AccessEntry = Schemas["AccessEntry"];
export type Member = Schemas["Member"];
export type MemberCreated = Schemas["MemberCreated"];
