import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Link, useParams } from "react-router";

import { ErrorState } from "@/components/ErrorState";
import { PageHeader } from "@/components/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, FormError, Select, Textarea } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { can, useSession } from "@/hooks/use-session";
import { clientsKey } from "@/hooks/query-keys";
import { ApiError } from "@/services/api-client";
import { clientsService, membersService } from "@/services/clients";
import type { BrandProfile, BrandProfileBody } from "@/types/api";

type ClientRole = "client_manager" | "client_editor" | "client_viewer";
const lines = (value: string) => value.split("\n").map((v) => v.trim()).filter(Boolean);

function BrandProfileCard({ clientId, editable }: { clientId: string; editable: boolean }) {
  const queryClient = useQueryClient();
  const key = ["clients", clientId, "brand-profile"];
  const profile = useQuery({ queryKey: key, queryFn: ({ signal }) => clientsService.getBrandProfile(clientId, signal) });
  const [draft, setDraft] = useState<Record<string, string> | null>(null);
  const save = useMutation({
    mutationFn: (body: BrandProfileBody) => clientsService.saveBrandProfile(clientId, body),
    onSuccess: (saved) => {
      queryClient.setQueryData(key, saved);
      setDraft(null);
    },
  });

  if (profile.isPending) return <Skeleton className="h-40" />;
  if (profile.isError) return <ErrorState title="Brand profile unavailable" message="It could not be loaded." />;
  const data: BrandProfile = profile.data;

  const startEditing = () =>
    setDraft({
      positioning: data.positioning ?? "",
      voice_and_tone: data.voice_and_tone ?? "",
      audiences: (data.audiences ?? []).join("\n"),
      value_propositions: (data.value_propositions ?? []).join("\n"),
      forbidden_claims: (data.forbidden_claims ?? []).join("\n"),
    });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!draft) return;
    save.mutate({
      positioning: draft.positioning ?? "",
      voice_and_tone: draft.voice_and_tone ?? "",
      audiences: lines(draft.audiences ?? ""),
      value_propositions: lines(draft.value_propositions ?? ""),
      forbidden_claims: lines(draft.forbidden_claims ?? ""),
    });
  };

  const fields: [keyof BrandProfileBody, string, boolean][] = [
    ["positioning", "Positioning", false],
    ["voice_and_tone", "Voice and tone", false],
    ["audiences", "Audiences (one per line)", true],
    ["value_propositions", "Value propositions (one per line)", true],
    ["forbidden_claims", "Forbidden claims (one per line)", true],
  ];

  return (
    <Card aria-label="Brand profile">
      <CardHeader>
        <div>
          <CardTitle>Brand profile</CardTitle>
          <CardDescription className="mt-1">
            {data.version === 0 ? "Not written yet." : `Version ${data.version}`}
          </CardDescription>
        </div>
        {editable && !draft && <Button variant="outline" size="sm" onClick={startEditing}>Edit</Button>}
      </CardHeader>
      <CardContent>
        {draft ? (
          <form onSubmit={submit} className="flex flex-col gap-4">
            {fields.map(([name, label]) => (
              <Field key={name} label={label} htmlFor={`bp-${name}`}>
                <Textarea id={`bp-${name}`} value={draft[name] ?? ""} maxLength={5000}
                          onChange={(event) => setDraft({ ...draft, [name]: event.target.value })} />
              </Field>
            ))}
            <FormError message={save.isError ? "The brand profile could not be saved." : null} />
            <div className="flex gap-2">
              <Button type="submit" disabled={save.isPending}>Save</Button>
              <Button variant="ghost" onClick={() => setDraft(null)}>Cancel</Button>
            </div>
          </form>
        ) : (
          <dl className="grid gap-4 sm:grid-cols-2">
            {fields.map(([name, label, isList]) => {
              const value = data[name];
              const text = isList ? (value as string[] | undefined)?.join(", ") : (value as string | undefined);
              return (
                <div key={name}>
                  <dt className="text-xs font-medium text-muted-foreground">{label.replace(" (one per line)", "")}</dt>
                  <dd className="mt-1 text-sm">{text || <span className="text-muted-foreground/60">—</span>}</dd>
                </div>
              );
            })}
          </dl>
        )}
      </CardContent>
    </Card>
  );
}

function AccessCard({ clientId, manage }: { clientId: string; manage: boolean }) {
  const queryClient = useQueryClient();
  const key = ["clients", clientId, "access"];
  const entries = useQuery({ queryKey: key, queryFn: ({ signal }) => clientsService.listAccess(clientId, signal) });
  const members = useQuery({
    queryKey: ["members"],
    queryFn: ({ signal }) => membersService.list(signal),
    enabled: manage,
  });
  const session = useSession().data;
  const [userId, setUserId] = useState("");
  const [role, setRole] = useState<ClientRole>("client_viewer");
  const refresh = () => void queryClient.invalidateQueries({ queryKey: key });
  const grant = useMutation({ mutationFn: () => clientsService.grantAccess(clientId, userId, role), onSuccess: refresh });
  const revoke = useMutation({ mutationFn: (target: string) => clientsService.revokeAccess(clientId, target), onSuccess: refresh });

  // Offer only active members who do not already have access to this client.
  const hasAccess = new Set((entries.data ?? []).map((entry) => entry.user_id));
  const candidates = (members.data ?? []).filter(
    (m) =>
      m.role !== "owner" && m.user_id !== session?.user.id && m.user_status === "active" && !hasAccess.has(m.user_id),
  );

  return (
    <Card aria-label="Client access">
      <CardHeader>
        <div>
          <CardTitle>Access</CardTitle>
          <CardDescription className="mt-1">Owners have automatic access. Everyone else needs a grant.</CardDescription>
        </div>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {entries.isPending ? <Skeleton className="h-16" /> : entries.isError ? (
          <ErrorState title="Access list unavailable" message="It could not be loaded." />
        ) : (
          <ul className="divide-y">
            {entries.data.map((entry) => (
              <li key={entry.user_id} className="flex items-center gap-3 py-2 text-sm">
                <span className="min-w-0 flex-1 truncate">{entry.display_name} <span className="text-muted-foreground">· {entry.email}</span></span>
                <Badge variant={entry.basis === "owner" ? "default" : "outline"}>{entry.role.replace("client_", "")}</Badge>
                {manage && entry.basis === "grant" && entry.user_id !== session?.user.id && (
                  <Button variant="ghost" size="sm" onClick={() => revoke.mutate(entry.user_id)}>Revoke</Button>
                )}
              </li>
            ))}
          </ul>
        )}
        {manage && (
          <form className="flex flex-col gap-2 sm:flex-row" aria-label="Grant access"
                onSubmit={(event) => { event.preventDefault(); if (userId) grant.mutate(); }}>
            <Select aria-label="Member" value={userId} onChange={(event) => setUserId(event.target.value)} className="flex-1">
              <option value="">Select a member…</option>
              {candidates.map((m) => <option key={m.user_id} value={m.user_id}>{m.display_name} ({m.email})</option>)}
            </Select>
            <Select aria-label="Client role" value={role} onChange={(event) => setRole(event.target.value as ClientRole)}>
              <option value="client_viewer">Viewer</option>
              <option value="client_editor">Editor</option>
              <option value="client_manager">Manager</option>
            </Select>
            <Button type="submit" disabled={!userId || grant.isPending}>Grant</Button>
          </form>
        )}
        <FormError message={grant.isError || revoke.isError ? "The access change was not applied." : null} />
      </CardContent>
    </Card>
  );
}

export function ClientDetailPage() {
  const { clientId = "" } = useParams();
  const session = useSession().data;
  const detail = useQuery({ queryKey: ["clients", clientId], queryFn: ({ signal }) => clientsService.get(clientId, signal), retry: false });
  const directory = useQuery({ queryKey: clientsKey, queryFn: ({ signal }) => clientsService.list(signal) });
  const manage = can(session, "client_access:manage");
  const directoryEntry = directory.data?.find((c) => c.id === clientId);
  // 404: no authorization to access the client. 403: accessible (e.g. directory only),
  // but this operation, reading client data, is not permitted.
  const notFound = detail.error instanceof ApiError && detail.error.status === 404;
  const forbidden = detail.error instanceof ApiError && detail.error.status === 403;

  if (detail.isPending) return <Skeleton className="h-48" />;

  if (forbidden && manage && directoryEntry) {
    // Directory visibility only (ADR-006 Amendment 1): manage access, no client data.
    return (
      <div className="flex flex-col gap-6">
        <PageHeader title={directoryEntry.name} description="You manage access to this client but cannot view its data."
                    actions={<Badge variant="outline">Directory only</Badge>} />
        <AccessCard clientId={clientId} manage />
      </div>
    );
  }
  if (notFound || forbidden) {
    return (
      <div className="flex flex-col items-start gap-3 py-12">
        <h1 className="text-xl font-semibold">{notFound ? "Client not found" : "No access to this client's data"}</h1>
        <p className="text-sm text-muted-foreground">
          {notFound ? "It does not exist, or you do not have access to it." : "Ask an owner or admin for a client grant."}
        </p>
        <Link to="/clients" className="text-sm text-primary hover:underline">Back to clients</Link>
      </div>
    );
  }
  if (detail.isError) return <ErrorState title="Client unavailable" message="The client could not be loaded." onRetry={() => void detail.refetch()} />;

  const client = detail.data;
  return (
    <div className="flex flex-col gap-6">
      <PageHeader title={client.name} description={`Client · ${client.slug}`}
                  actions={<Badge>{client.access_role.replace("client_", "")}</Badge>} />
      <BrandProfileCard clientId={clientId} editable={client.permissions.includes("brand_profile:update")} />
      {(manage || client.permissions.includes("client_access:read")) && <AccessCard clientId={clientId} manage={manage} />}
    </div>
  );
}
