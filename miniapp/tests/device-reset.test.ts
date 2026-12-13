import { expect, it, vi } from "vitest";
import { DraftStore } from "../src/draft";
import type { MeetingState } from "../src/mandate";
import { MemoryStore, TelegramStore, type TelegramStorageApi } from "../src/storage";

const storageApi = {
  setItem: vi.fn(),
  getItem: vi.fn(),
  removeItem: vi.fn(),
} satisfies TelegramStorageApi;

it("waits for Telegram to confirm that the storage was cleared", async () => {
  const clear = vi.fn<NonNullable<TelegramStorageApi["clear"]>>();
  const store = new TelegramStore({ ...storageApi, clear }, "SecureStorage", true);
  const cleared = store.clear();
  expect(clear).toHaveBeenCalledOnce();
  clear.mock.calls[0]![0](null, true);
  await expect(cleared).resolves.toBeUndefined();
});

it.each([
  { error: null, cleared: false },
  { error: "UNSUPPORTED", cleared: undefined },
])("rejects an unconfirmed storage reset ($error, $cleared)", async ({ error, cleared }) => {
  const store = new TelegramStore({ ...storageApi, clear: done => done(error, cleared) }, "DeviceStorage", true);
  await expect(store.clear()).rejects.toMatchObject({ area: "DeviceStorage" });
});

it("waits for a draft already being saved before clearing its storage", async () => {
  const device = new MemoryStore();
  let startWrite!: () => void;
  let finishWrite!: () => void;
  const writeStarted = new Promise<void>(resolve => { startWrite = resolve; });
  const pendingWrite = new Promise<void>(resolve => { finishWrite = resolve; });
  vi.spyOn(device, "set").mockImplementationOnce(() => {
    startWrite();
    return pendingWrite;
  });
  const drafts = new DraftStore(device, new MemoryStore(false));
  const state: MeetingState = {
    slots: [], timezone: "UTC", places: [], excluded: [], time_weight: 50, reservation: 0.4,
    max_rounds: 6, confirm_before_agreeing: true, private_calendar: false, deposit_stars: 0,
  };
  const saving = drafts.save(state);
  const clear = vi.fn();
  const clearing = drafts.waitForWrites().then(clear);
  await writeStarted;
  expect(clear).not.toHaveBeenCalled();
  finishWrite();
  await saving;
  await clearing;
  expect(clear).toHaveBeenCalledOnce();
});
