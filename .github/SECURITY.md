# Security

## Reporting a problem

Please report a security problem privately, not in a public issue: on the repository's **Security** tab, choose
**Report a vulnerability**. Say what you did, what happened, and the version (`kakapo --version`, or the commit
of your checkout). Fixes go into the latest release and `main`; older releases are not patched.

## How the studio is exposed

Kakapo runs on your own computer and has no sign-in.

- **It listens on 127.0.0.1 only.** It refuses requests that reach it under another name (a web page whose name was
  pointed at your computer), changing requests sent by another site's page, and requests passed on through a proxy.
  Any program or user account on the same computer can still drive it: treat it like any other local tool.
- **On your network only with a phone key.** When you make the key for the iPhone app (`studio/custom/phone_key`), the
  studio also listens on your local network and answers other devices only when they send that key. The key travels
  over plain HTTP, so use it on networks you trust. Without a key the studio refuses to listen on any other address.
  A forwarder that adds no proxy headers of its own (`ssh -L`, a tunnel that rewrites the Host) looks like your own
  computer to the studio: forward the port only to people you would let sit at your keyboard.
- **A plugin is a program.** Setting up or using a plugin runs its code on your computer with your permissions. Add
  only plugins you trust, as you would any software. Nothing runs when a plugin is merely added, and a project file
  cannot add or run one.
- **A project file from someone else is not believed.** What a received `.vsproj` says about who made its audio and
  under which licence counts only against it: the licence check asks you to state the rights yourself.
- **Keys for hosted speech services** are never stored by the studio. `work/remote.json` names the environment variable
  that holds the key; only that service's worker receives it, and it is sent only to the address you configured. Use an
  `https://` address: over `http://` the key is sent in the clear.
- **Models and packages are downloaded** from their publishers when you set a model up. Package versions are pinned;
  their hashes and the models' revisions are not.

## Not security problems

- A plugin you added doing something you did not expect: a plugin is a program you chose to run.
- Another program on your own computer reaching the studio at 127.0.0.1.
- The AI mark in exported files being removable: it is metadata, not a watermark (docs/USAGE.md).
