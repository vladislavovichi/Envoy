import * as ed from "@noble/ed25519";

import { fromBase64Url, toBase64Url } from "./base64";
import { StorageUnavailable, type KeyValueStore } from "./storage";

export const SEED_KEY = "envoy_owner_seed";

export interface SigningChallenge {
  id: string;
  purpose: "enroll" | "set_recovery" | "recover_owner" | "mandate" | "cancel_mandate" | "delegate" | "escalation" | "revoke_key";
  bytes_to_sign: string;
  expires_at: string;
}

export async function publicKeyOf(seed: Uint8Array): Promise<Uint8Array> {
  return ed.getPublicKeyAsync(seed);
}

export async function signBytes(seed: Uint8Array, message: Uint8Array): Promise<Uint8Array> {
  return ed.signAsync(message, seed);
}

export async function createRecovery(): Promise<{code: string; publicKey: string}> {
  const seed = crypto.getRandomValues(new Uint8Array(32));
  return { code: toBase64Url(seed), publicKey: toBase64Url(await publicKeyOf(seed)) };
}

export class OwnerKey {
  private slot = SEED_KEY;

  async select(publicKey: string): Promise<void> {
    const current = await this.secure.get(SEED_KEY);
    if (current && toBase64Url(await publicKeyOf(fromBase64Url(current))) === publicKey) {
      this.slot = SEED_KEY;
      return;
    }
    this.slot = SEED_KEY + "_" + publicKey;
  }

  async stageRecovery(code: string, expected: string) {
    const text = code.trim();
    const invalid = new Error("Проверьте резервный код. Он неверен или уже использован.");
    if (!/^[A-Za-z0-9_-]{43}$/.test(text)) throw invalid;
    const backup = fromBase64Url(text);
    if (toBase64Url(backup) !== text || toBase64Url(await publicKeyOf(backup)) !== expected) throw invalid;

    // Keep the old key usable until the server confirms the replacement.
    const seed = crypto.getRandomValues(new Uint8Array(32));
    const publicKey = toBase64Url(await publicKeyOf(seed));
    const slot = SEED_KEY + "_" + publicKey;
    await this.secure.set(slot, toBase64Url(seed));
    if (await this.secure.get(slot) !== toBase64Url(seed)) {
      throw new Error("Не удалось сохранить новый ключ на устройстве.");
    }
    return {
      publicKey,
      sign: async (bytes: string) => {
        const payload = fromBase64Url(bytes);
        const proofs = new Uint8Array(128);
        proofs.set(await signBytes(backup, payload));
        proofs.set(await signBytes(seed, payload), 64);
        return toBase64Url(proofs);
      },
    };
  }

  constructor(private readonly secure: KeyValueStore) {}

  get supported(): boolean {
    return this.secure.available;
  }

  async checkSupport(): Promise<boolean> {
    if (!this.supported) return false;
    try {
      await this.secure.get(SEED_KEY);
      return true;
    } catch (error) {
      if (error instanceof StorageUnavailable) return error.code !== "UNSUPPORTED";
      throw error;
    }
  }

  private async seed(): Promise<Uint8Array | null> {
    const stored = await this.secure.get(this.slot);
    return stored === null ? null : fromBase64Url(stored);
  }

  async exists(): Promise<boolean> {
    return this.supported && (await this.seed()) !== null;
  }

  async create(): Promise<string> {
    const existing = await this.seed();
    if (existing !== null) return toBase64Url(await publicKeyOf(existing));
    const seed = crypto.getRandomValues(new Uint8Array(32));
    await this.secure.set(SEED_KEY, toBase64Url(seed));
    return toBase64Url(await publicKeyOf(seed));
  }

  async signChallenge(challenge: SigningChallenge): Promise<string> {
    const seed = await this.seed();
    if (seed === null) throw new Error("Ключ владельца не создан на этом устройстве");
    return toBase64Url(await signBytes(seed, fromBase64Url(challenge.bytes_to_sign)));
  }
}
