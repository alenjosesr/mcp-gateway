/**
 * Unknown apps: valid company tokens that were refused because no app has
 * their client ID. One click adds the client ID to an app.
 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { enc, get, post } from "../api/client";
import type { UnknownClient } from "../api/types";
import { ago } from "../lib/format";
import { LIVE } from "../lib/live";
import { Table, Td, Th } from "./Table";
import { ErrorBox } from "./ui/feedback";
import { useToast } from "./ui/overlay";
import { Button, Panel, Select } from "./ui/primitives";

export function UnknownClients({ apps }: { apps: string[] }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const unknown = useQuery({ queryKey: ["unknown-clients"], queryFn: () => get<UnknownClient[]>("/api/unknown-clients"), refetchInterval: LIVE });
  const [target, setTarget] = useState<Record<string, string>>({});
  const add = useMutation({
    mutationFn: ({ client, app }: { client: UnknownClient; app: string }) => post(`/api/apps/${enc(app)}/clients`, { client_id: client.client_id }),
    onSuccess: (_, { client, app }) => {
      toast(`${client.client_id} is now ${app}. Its tokens work within seconds.`);
      queryClient.invalidateQueries({ queryKey: ["unknown-clients"] });
      queryClient.invalidateQueries({ queryKey: ["apps"] });
      queryClient.invalidateQueries({ queryKey: ["app", app] });
    },
  });
  if (!unknown.data?.length) return null;
  return (
    <Panel className="mt-5 overflow-hidden">
      <div className="px-5 pb-2 pt-4">
        <h2 className="text-[18px]">Unknown apps</h2>
        <p className="mt-1 text-[13px] text-muted">These sent a valid company token, but no app has their client ID, so they got 401. Add one to an app to let it in.</p>
      </div>
      <Table label="Unknown apps">
        <thead>
          <tr>
            <Th>Client ID</Th>
            <Th>Last tried</Th>
            <Th>Add to app</Th>
          </tr>
        </thead>
        <tbody>
          {unknown.data.map((c) => {
            const app = target[c.id] ?? apps[0] ?? "";
            return (
              <tr key={c.id}>
                <Td primary>
                  <code className="font-mono text-[12.5px] text-ink">{c.client_id}</code>
                </Td>
                <Td className="text-muted">{ago(c.last_seen_at)}</Td>
                <Td>
                  <div className="flex items-center gap-2">
                    <Select aria-label={`App for ${c.client_id}`} className="max-w-[220px]" value={app} onChange={(e) => setTarget({ ...target, [c.id]: e.target.value })}>
                      {apps.map((a) => (
                        <option key={a} value={a}>
                          {a}
                        </option>
                      ))}
                    </Select>
                    <Button size="sm" variant="quiet" edits disabled={!app} busy={add.isPending && add.variables?.client.id === c.id} onClick={() => add.mutate({ client: c, app })}>
                      Add to {app || "an app"}
                    </Button>
                  </div>
                </Td>
              </tr>
            );
          })}
        </tbody>
      </Table>
      <ErrorBox error={add.error} what="Adding the client ID" className="m-4" />
    </Panel>
  );
}
