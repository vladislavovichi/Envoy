import { expect, it } from "vitest";
import { verifyAsync } from "@noble/ed25519";
import { MemoryStore } from "../src/storage";
import { OwnerKey, createRecovery, publicKeyOf } from "../src/crypto";
import { fromBase64Url, toBase64Url } from "../src/base64";

it("keeps the previous signing key usable on failure and selects the recovered key after restart", async () => {
  const storage = new MemoryStore();
  const owner = new OwnerKey(storage);
  const old = await owner.create();
  const backup = await createRecovery();
  expect([...storage.values.values()]).not.toContain(backup.code);
  await expect(owner.stageRecovery("wrong", backup.publicKey)).rejects.toThrow();
  const pending = await owner.stageRecovery(backup.code, backup.publicKey);
  const bytes = new Uint8Array([5,6]);
  const challenge = { id:"x", purpose:"mandate" as const, bytes_to_sign:toBase64Url(bytes), expires_at:"" };
  const signedBy = async (key: OwnerKey, pub: string) =>
    verifyAsync(fromBase64Url(await key.signChallenge(challenge)), bytes, fromBase64Url(pub));
  expect(await signedBy(owner, old)).toBe(true);
  const proofs = fromBase64Url(await pending.sign(challenge.bytes_to_sign));
  expect(await verifyAsync(proofs.slice(0,64), bytes, fromBase64Url(backup.publicKey))).toBe(true);
  expect(await verifyAsync(proofs.slice(64), bytes, fromBase64Url(pending.publicKey))).toBe(true);
  const reopened = new OwnerKey(storage);
  await reopened.select(pending.publicKey);
  expect(await signedBy(reopened,pending.publicKey)).toBe(true);
  expect(await signedBy(reopened,old)).toBe(false);
  expect(toBase64Url(await publicKeyOf(fromBase64Url(backup.code)))).toEqual(backup.publicKey);
});
