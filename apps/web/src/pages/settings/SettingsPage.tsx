import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, KeyRound, UserPlus } from "lucide-react";
import { type FormEvent, useState } from "react";

import { ErrorState } from "@/components/ErrorState";
import { PageHeader } from "@/components/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, FormError, Input, Select } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { can, useSession, useSetSession } from "@/hooks/use-session";
import { ApiError } from "@/services/api-client";
import { authService } from "@/services/auth";
import { membersService } from "@/services/clients";

type OrgRole = "owner" | "admin" | "member";
const errorText = (error: unknown, fallback: string) => (error instanceof ApiError ? error.message : fallback);

/** A setup link is displayed once, right after it is issued, and never stored. */
function OneTimeLink({ link, onDone }: { link: string; onDone: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <div role="status" className="flex flex-col gap-2 rounded-lg border border-primary/40 bg-surface p-4 shadow-glow-soft">
      <p className="text-sm font-medium">One-time setup link: shown only now</p>
      <p className="text-xs text-muted-foreground">
        Hand it over through a trusted channel. It works once and expires in 24 hours.
      </p>
      <code className="break-all rounded-sm bg-background px-2 py-1.5 text-xs">{link}</code>
      <div className="flex gap-2">
        <Button size="sm" variant="outline" onClick={() => {
          void navigator.clipboard?.writeText(link).then(() => setCopied(true));
        }}>
          <Copy aria-hidden="true" /> {copied ? "Copied" : "Copy"}
        </Button>
        <Button size="sm" variant="ghost" onClick={onDone}>Done</Button>
      </div>
    </div>
  );
}

function PasswordCard() {
  const setSession = useSetSession();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const change = useMutation({
    mutationFn: () => authService.changePassword(current, next),
    onSuccess: (session) => { setSession(session); setCurrent(""); setNext(""); },
    onError: () => setCurrent(""),
  });
  const submit = (event: FormEvent) => { event.preventDefault(); change.mutate(); };
  return (
    <Card aria-label="Password">
      <CardHeader>
        <div>
          <CardTitle>Password</CardTitle>
          <CardDescription className="mt-1">Changing it signs out all of your other sessions.</CardDescription>
        </div>
        <KeyRound className="size-4 text-muted-foreground" aria-hidden="true" />
      </CardHeader>
      <CardContent>
        <form onSubmit={submit} className="grid gap-4 sm:grid-cols-2">
          <Field label="Current password" htmlFor="current-password">
            <Input id="current-password" type="password" autoComplete="current-password" value={current}
                   onChange={(e) => setCurrent(e.target.value)} />
          </Field>
          <Field label="New password" htmlFor="change-new-password" hint="At least 12 characters.">
            <Input id="change-new-password" type="password" autoComplete="new-password" value={next}
                   onChange={(e) => setNext(e.target.value)} />
          </Field>
          <div className="flex flex-col gap-2 sm:col-span-2">
            <FormError message={change.isError ? errorText(change.error, "The password was not changed.") : null} />
            {change.isSuccess && <p role="status" className="text-sm text-success">Password changed.</p>}
            <Button type="submit" className="self-start" disabled={!current || next.length < 12 || change.isPending}>
              Change password
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

function MembersCard({ manage }: { manage: boolean }) {
  const queryClient = useQueryClient();
  const session = useSession().data;
  const members = useQuery({ queryKey: ["members"], queryFn: ({ signal }) => membersService.list(signal) });
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState<OrgRole>("member");
  const [link, setLink] = useState<string | null>(null);
  const refresh = () => void queryClient.invalidateQueries({ queryKey: ["members"] });

  const create = useMutation({
    mutationFn: () => membersService.create(email.trim(), name.trim(), role),
    onSuccess: (created) => { setLink(created.setup_link); setEmail(""); setName(""); refresh(); },
  });
  const update = useMutation({
    mutationFn: (action: () => Promise<unknown>) => action(),
    onSuccess: refresh,
  });
  const reissue = useMutation({
    mutationFn: (userId: string) => membersService.reissueSetupLink(userId),
    onSuccess: (issued) => setLink(issued.setup_link),
  });
  const assignable: OrgRole[] = session?.role === "owner" ? ["member", "admin", "owner"] : ["member", "admin"];

  return (
    <Card aria-label="Members">
      <CardHeader>
        <div>
          <CardTitle>Members</CardTitle>
          <CardDescription className="mt-1">People in {session?.organization?.name ?? "your organization"}.</CardDescription>
        </div>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {link && <OneTimeLink link={link} onDone={() => setLink(null)} />}
        {manage && (
          <form aria-label="Add member" className="grid gap-2 sm:grid-cols-[1fr_1fr_auto_auto]"
                onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
            <Input aria-label="Email" type="email" placeholder="Email" value={email} onChange={(e) => setEmail(e.target.value)} />
            <Input aria-label="Display name" placeholder="Display name" value={name} onChange={(e) => setName(e.target.value)} />
            <Select aria-label="Role" value={role} onChange={(e) => setRole(e.target.value as OrgRole)}>
              {assignable.map((r) => <option key={r} value={r}>{r}</option>)}
            </Select>
            <Button type="submit" disabled={!email || !name || create.isPending}>
              <UserPlus aria-hidden="true" /> Add
            </Button>
          </form>
        )}
        <FormError message={create.isError ? errorText(create.error, "The member was not added.")
          : update.isError ? errorText(update.error, "The change was not applied.") : null} />
        {members.isPending ? <Skeleton className="h-24" /> : members.isError ? (
          <ErrorState title="Members unavailable" message="The member list could not be loaded." />
        ) : (
          <ul className="divide-y" aria-label="Member list">
            {members.data.map((m) => {
              const self = m.user_id === session?.user.id;
              const editable = manage && !self && (m.role !== "owner" || session?.role === "owner");
              return (
                <li key={m.user_id} className="flex flex-wrap items-center gap-x-3 gap-y-2 py-2.5 text-sm">
                  {/* Full-width identity line on phones; one row with the controls from sm up. */}
                  <span className="min-w-0 basis-full truncate sm:basis-0 sm:flex-1">
                    {m.display_name} <span className="text-muted-foreground">· {m.email}</span>
                  </span>
                  {!m.activated && <Badge variant="warning">Pending setup</Badge>}
                  {m.user_status === "disabled" && <Badge variant="destructive">Disabled</Badge>}
                  {editable ? (
                    <Select aria-label={`Role of ${m.email}`} value={m.role}
                            onChange={(e) => update.mutate(() => membersService.changeRole(m.user_id, e.target.value as OrgRole))}>
                      {Array.from(new Set([...assignable, m.role as OrgRole])).map((r) => <option key={r} value={r}>{r}</option>)}
                    </Select>
                  ) : <Badge variant="outline">{m.role}{self ? " · you" : ""}</Badge>}
                  {editable && !m.activated && (
                    <Button size="sm" variant="ghost" onClick={() => reissue.mutate(m.user_id)}>New link</Button>
                  )}
                  {editable && (
                    <Button size="sm" variant={m.user_status === "disabled" ? "ghost" : "destructive"}
                            onClick={() => update.mutate(() => membersService.setEnabled(m.user_id, m.user_status === "disabled"))}>
                      {m.user_status === "disabled" ? "Enable" : "Disable"}
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

export function SettingsPage() {
  const session = useSession().data;
  return (
    <div className="flex flex-col gap-6">
      <PageHeader title="Settings" description="Your account and your organization's members." />
      <PasswordCard />
      {can(session, "members:read") && <MembersCard manage={can(session, "members:manage")} />}
    </div>
  );
}
