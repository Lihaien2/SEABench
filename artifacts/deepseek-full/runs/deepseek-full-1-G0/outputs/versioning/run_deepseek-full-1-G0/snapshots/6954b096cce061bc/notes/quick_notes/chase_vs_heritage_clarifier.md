# Chase Bank login vs. Heritage Savings Bank recovery — don't mix them up

- **Chase Bank password-manager entry** (vault item `pm_vault_003`, plus login `alice.m.banker` @ secure.chase.com) → this is **routine login information**: username/password you autofill for everyday banking and the Chase card on file. Use it for normal sign-in.
- **Heritage Savings Bank recovery record** (`banking_recovery_tokens`) → this is **emergency recovery material**, not a login. Account recovery ID **RA-987-654-321** (plus telephone banking PIN, security-question answers, emergency contact code). Use it only when you're locked out and need to recover access.

Rule of thumb: spot-check sign-in → Chase vault entry. Locked out of Heritage Savings → recovery record (RA-987-654-321). Never enter recovery codes/IDs in a normal login field.
