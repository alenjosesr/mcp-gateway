# Upgrading

## From 1.1 to release 2

Copies of 1.1 and release 2 can share one database while you roll out, and
you can roll back to 1.1. The database changes only add things, and a 1.1
copy leaves out rules it is too old to read instead of giving their tools to
everyone (ADR section 17). A few things 1.1 can't protect, so:

- **Finish the rollout before you set up company tokens or groups.** A 1.1
  copy doesn't know about `groups` on rules. Its app page shows a rule for
  some groups as a rule for everyone, and saving the app's rules there
  stores it for everyone.
- **Never edit app rules on a 1.1 copy during a rollback.** Behind a load
  balancer any copy may answer, so leave app rules alone until every copy
  runs the same release. To stay on 1.1 for longer, remove the group rules
  first, on a release 2 copy before you roll back.
- **Console sessions are stored differently, so 1.1 can't read them.** A 1.1
  copy takes any session it finds as the admin, which would make a company
  viewer an admin there. So 1.1 copies find no session release 2 made, and
  show the login page instead. While both run behind one load balancer, you
  may be asked to log in again when a request lands on a 1.1 copy; logging
  in there works on every copy. Sessions made by 1.1 keep working after the
  upgrade.
