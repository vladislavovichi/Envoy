import { expect, it } from "vitest";
import { ApiClient, type Fetch } from "../src/api";

it("requests the selected list and sends role changes for the selected Telegram ID", async () => {
  const calls: [string, string][] = [];
  const fetch: Fetch = async (path, init) => {
    calls.push([path, init?.method ?? "GET"]);
    return Response.json({ users: [], more: false });
  };
  const api = new ApiClient("", "signed", fetch);
  await api.adminUsers(false, "Аня & @ana", 0);
  await api.adminUsers(true, "", 42);
  await api.setAdmin(1234567890123, true);
  await api.setAdmin(1234567890123, false);
  await api.resetInvites();
  expect(calls).toEqual([
    ["/miniapp/admin/users?admins=0&q=%D0%90%D0%BD%D1%8F+%26+%40ana&after=0", "GET"],
    ["/miniapp/admin/users?admins=1&q=&after=42", "GET"],
    ["/miniapp/admin/users/1234567890123", "PUT"],
    ["/miniapp/admin/users/1234567890123", "DELETE"],
    ["/miniapp/admin/invites", "DELETE"],
  ]);
});

it("reports lost admin rights instead of showing an empty list", async () => {
  const api = new ApiClient("", "signed", async () => new Response(null, { status: 403 }));
  await expect(api.adminUsers(true, "", 0)).rejects.toMatchObject({ status: 403 });
});
