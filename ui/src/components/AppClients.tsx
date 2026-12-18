/**
 * Company token clients of one app: the client IDs whose tokens from the
 * company login (MCPGW_OIDC_ISSUER) count as this app on /mcp.
 */
import { useState, type FormEvent } from "react";
import { useMutation } from "@tanstack/react-query";
import { del, enc, post } from "../api/client";
import type { AppClient } from "../api/types";
import { ago } from "../lib/format";
import { Table, Td, Th } from "./Table";
import { ErrorBox, Notice } from "./ui/feedback";
import { useToast } from "./ui/overlay";
import { Button, Input, Panel } from "./ui/primitives";
import { EditOnly } from "../lib/role";

export function AppClients({ app, clients, issuer, onChange }: { app: string; clients: AppClient[]; issuer: string | null; onChange: () => void }) {
  const toast = useToast();
  const [clientId, setClientId] = useState("");
  const add = useMutation({
    mutationFn: () => post(`/api/apps/${enc(app)}/clients`, { client_id: clientId.trim() }),
    onSuccess: () => {
      toast(`${app} now accepts company tokens of ${clientId.trim()}, within seconds.`);
      setClientId("");
      onChange();
    },
  });
  const remove = useMutation({
    mutationFn: (c: AppClient) => del(`/api/apps/${enc(app)}/clients/${enc(c.id)}`),
    onSuccess: (_, c) => {
      toast(`Tokens of ${c.client_id} get 401 within seconds.`);
      onChange();
    },
    onError: (e) => toast(`Removing didn't work: ${(e as Error).message}`, "bad"),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (clientId.trim()) add.mutate();
  };

  return (
    <Panel className="p-6">
      <h2 className="text-[20px]">Company tokens</h2>
      <p className="mb-3 mt-1 text-[13px] text-muted">Instead of a key, the app may send a token from your company login. Its client ID says which app it is.</p>
      {!issuer ? (
        <Notice tone="info">Company tokens are off. Set MCPGW_OIDC_ISSUER to your company login to use them.</Notice>
      ) : (
        <>
          {clients.length > 0 && (
            <Table label="Client IDs">
              <thead>
                <tr>
                  <Th>Client ID</Th>
                  <Th>Last seen</Th>
                  <Th>
                    <span className="visually-hidden">Actions</span>
                  </Th>
                </tr>
              </thead>
              <tbody>
                {clients.map((c) => (
                  <tr key={c.id}>
                    <Td primary>
                      <code className="font-mono text-[12.5px] text-ink">{c.client_id}</code>
                    </Td>
                    <Td className="text-muted">{c.last_seen_at ? ago(c.last_seen_at) : "not yet"}</Td>
                    <Td actions className="text-right">
                      <Button variant="danger" size="sm" onClick={() => remove.mutate(c)} edits busy={remove.isPending && remove.variables?.id === c.id} aria-label={`Remove ${c.client_id}`}>
                        Remove
                      </Button>
                    </Td>
                  </tr>
                ))}
              </tbody>
            </Table>
          )}
          <EditOnly>
            <form onSubmit={submit} className="mt-3 flex flex-wrap items-center gap-2">
              <label htmlFor="add-client-id" className="text-[13px] text-muted">
                Add a client ID
              </label>
              <Input id="add-client-id" mono className="max-w-[300px]" value={clientId} onChange={(e) => setClientId(e.target.value)} placeholder="support-assistant" maxLength={200} />
              <Button type="submit" variant="quiet" size="sm" busy={add.isPending} disabled={!clientId.trim()}>
                Add
              </Button>
            </form>
          </EditOnly>
          <p className="mt-2 text-[12.5px] text-muted">
            From <code className="font-mono">{issuer}</code>.
          </p>
          <ErrorBox error={add.error} what="Adding the client ID" className="mt-3" />
        </>
      )}
    </Panel>
  );
}
