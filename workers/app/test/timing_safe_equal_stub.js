// crypto.subtle.timingSafeEqual is a Workers extension to Web Crypto that Node lacks. node:crypto
// has the same compare, and it too throws on buffers of unequal length.
import { timingSafeEqual } from "node:crypto";

crypto.subtle.timingSafeEqual ??= (a, b) => timingSafeEqual(new Uint8Array(a), new Uint8Array(b));
