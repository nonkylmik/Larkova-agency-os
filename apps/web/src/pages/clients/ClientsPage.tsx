import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Building2, ChevronRight, Plus } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link } from "react-router";

import { ErrorState } from "@/components/ErrorState";
import { PageHeader } from "@/components/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { FormError, Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { clientsKey } from "@/hooks/query-keys";
import { can, useSession } from "@/hooks/use-session";
import { ApiError } from "@/services/api-client";
import { clientsService } from "@/services/clients";
import type { ClientSummary } from "@/types/api";

const BASIS_LABEL: Record<ClientSummary["access_basis"], string> = {
  owner: "Owner",
  grant: "Granted",
  directory: "Directory only",
};

function CreateClient() {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const create = useMutation({
    mutationFn: () => clientsService.create(name.trim()),
    onSuccess: () => {
      setName("");
      void queryClient.invalidateQueries({ queryKey: clientsKey });
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (name.trim()) create.mutate();
  };
  return (
    <form onSubmit={submit} className="flex flex-col gap-2 sm:flex-row" aria-label="Create client">
      <Input aria-label="New client name" placeholder="New client name" value={name}
             onChange={(event) => setName(event.target.value)} maxLength={200} />
      <Button type="submit" disabled={!name.trim() || create.isPending}>
        <Plus aria-hidden="true" /> Create client
      </Button>
      {create.isError && (
        <FormError message={create.error instanceof ApiError ? create.error.message : "Could not create the client."} />
      )}
    </form>
  );
}

export function ClientsPage() {
  const session = useSession().data;
  const clients = useQuery({ queryKey: clientsKey, queryFn: ({ signal }) => clientsService.list(signal) });

  return (
    <div className="flex flex-col gap-6">
      <PageHeader title="Clients" description="Client accounts you can access. Data access requires a grant or the owner role." />
      {can(session, "clients:create") && <CreateClient />}
      <Card>
        <CardHeader>
          <CardTitle>Client accounts</CardTitle>
        </CardHeader>
        <CardContent>
          {clients.isPending ? (
            <div className="flex flex-col gap-2" aria-label="Loading clients">
              <Skeleton className="h-12" />
              <Skeleton className="h-12" />
            </div>
          ) : clients.isError ? (
            <ErrorState title="Clients unavailable" message="The client list could not be loaded."
                        onRetry={() => void clients.refetch()} />
          ) : clients.data.length === 0 ? (
            <p className="py-6 text-center text-sm text-muted-foreground">
              No clients yet{can(session, "clients:create") ? ". Create the first one above." : ", or none shared with you."}
            </p>
          ) : (
            <ul className="divide-y" aria-label="Client list">
              {clients.data.map((client) => (
                <li key={client.id}>
                  <Link to={`/clients/${client.id}`}
                        className="flex items-center gap-3 rounded-md px-2 py-3 hover:bg-secondary">
                    <span className="grid size-8 place-items-center rounded-lg border bg-surface text-muted-foreground">
                      <Building2 className="size-4" aria-hidden="true" />
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-medium">{client.name}</span>
                      <span className="block truncate text-xs text-muted-foreground">
                        {client.access_role ? client.access_role.replace("client_", "") : "no data access"}
                        {client.status === "archived" && " · archived"}
                      </span>
                    </span>
                    <Badge variant={client.access_basis === "directory" ? "outline" : "default"}>
                      {BASIS_LABEL[client.access_basis]}
                    </Badge>
                    <ChevronRight className="size-4 text-muted-foreground" aria-hidden="true" />
                  </Link>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
