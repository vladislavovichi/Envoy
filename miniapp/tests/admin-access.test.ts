import { expect, it } from "vitest";
import { ApiClient, type Fetch } from "../src/api";

it("requests the selected list and sends role changes for the selected Telegram ID", async () => {
  const calls: [string, string][] = [];
  const fetch: Fetch = async (path, init) => {
    calls.push([path, init?.method ?? "GET"]);
    return Response.json({ users: [], more: false });
  };
  const api = new ApiClient("", "signed", fetch);
  await api.adminUsers(false, "Аня & @ana", 0, "admin");
  await api.adminUsers(true, "", 42, "admin");
  await api.setAccess(1234567890123, true, "admin");
  await api.setAccess(1234567890123, false, "admin");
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
  await expect(api.adminUsers(true, "", 0, "admin")).rejects.toMatchObject({ status: 403 });
});

it("creates a username-bound admin invitation without exposing the name in the URL", async () => {
  const api = new ApiClient("", "signed", async (path, init) => {
    expect(path).toBe("/miniapp/admin/invites");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ username: "new_user" });
    return Response.json({ command: "/start admin_example" });
  });
  expect(await api.invite("new_user", "admin")).toEqual({ command: "/start admin_example" });
});

it("uses separate endpoints for user access and admin privileges", async () => {
  const calls: string[] = [];
  const api = new ApiClient("", "signed", async (path, init) => {
    calls.push((init?.method ?? "GET") + " " + path);
    return Response.json({});
  });
  await api.adminUsers(true, "", 0, "user");
  await api.setAccess(55, true, "user");
  await api.setAccess(55, false, "user");
  await api.invite("someone", "user");
  expect(calls).toEqual([
    "GET /miniapp/admin/members?granted=1&q=&after=0",
    "PUT /miniapp/admin/members/55",
    "DELETE /miniapp/admin/members/55",
    "POST /miniapp/admin/member-invites",
  ]);
});
