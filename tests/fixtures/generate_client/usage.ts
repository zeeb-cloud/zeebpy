// Type-level checks against client.ts (the golden file), compiled by
// tests/test_generate_client.py under strict settings. Every `@ts-expect-error`
// is an assertion: the line after it must NOT compile.
import {
  ApiError,
  createClient,
  operations,
  type Client,
  type ClientOptions,
  type OperationInfo,
  type PageUserOut,
  type Role,
  type Shape,
  type UserOut,
} from "./client.ts";

const options: ClientOptions = {
  baseUrl: "https://api.example.com",
  credentials: "include",
  headers: () => ({ Authorization: "Bearer token" }),
  fetch: (input, init) => fetch(input, init),
};
const api: Client = createClient(options);
const sameOrigin: Client = createClient();

// Wrapping fetch: CSRF header plus one retry after re-authentication.
async function refreshSession(): Promise<void> {}
const wrapped: Client = createClient({
  headers: { "X-Requested-With": "fetch" },
  fetch: async (input, init) => {
    const headers = new Headers(init?.headers);
    headers.set("X-CSRF-Token", "token");
    const response = await fetch(input, { ...init, headers });
    if (response.status !== 401) return response;
    await refreshSession();
    return fetch(input, { ...init, headers });
  },
});

export async function exercise(signal: AbortSignal): Promise<unknown[]> {
  const page: PageUserOut = await api.listUsers(
    { limit: 10, role: "admin", ids: ["a", "b"], search: null },
    { signal },
  );
  const first: UserOut | undefined = page.items[0];
  const role: Role | undefined = first?.role;
  const created: UserOut = await api.createUser({ name: "Ada", role: "member" });
  const deleted: void = await api.deleteUser(created.id);
  const updated: UserOut = await api.updateUser(created.id, undefined, { reason: "typo" });
  const file: Blob = await api.download("a/b.txt");
  const badge: Blob = await sameOrigin.badge();
  const shape: Shape = await wrapped.postsRetrieve("1");
  const radius: number = shape.kind === "circle" ? shape.radius : shape.side;
  const raw: unknown = await api.raw();
  const stats: Record<string, number> = await api.fetchStats({ window: "week" });
  const perDay: number | undefined = stats["monday"];
  const thing = await api.thing("a", "b", { "page[size]": 5 });
  const token = await api.token(new URLSearchParams({ username: "u", password: "p" }));
  const uploaded = await api.upload(new FormData());
  const member: UserOut = await api.getApiV1OrgsOrgIdMembersMemberId("org", 7);

  // @ts-expect-error -- the user id is a string
  await api.getUser(42);
  // @ts-expect-error -- the reason query parameter is required
  await api.updateUser("1", undefined);
  // @ts-expect-error -- "owner" is not a Role
  await api.listUsers({ role: "owner" });
  // @ts-expect-error -- name is required
  await api.createUser({});
  // @ts-expect-error -- no such operation
  await api.listUser();
  // @ts-expect-error -- org members take a numeric member id
  await api.getApiV1OrgsOrgIdMembersMemberId("org", "7");

  let failure: [number, string, unknown, unknown] | undefined;
  try {
    await api.getUser("missing");
  } catch (error) {
    if (error instanceof ApiError) {
      failure = [error.status, error.code, error.details, error.body];
    }
  }

  const info: OperationInfo = operations.listUsers;
  const method: "GET" = operations.listUsers.method;
  const names: (keyof Client)[] = ["listUsers", "postsDestroy"];
  const everyOperation: readonly OperationInfo[] = Object.values(operations);

  return [
    first, role, deleted, updated, file, badge, radius, raw, perDay, thing,
    token.access_token, uploaded, member, failure, info, method, names, everyOperation,
  ];
}
