"""Who owns a shared resource, and who stops it."""

from __future__ import annotations

import os
import unittest

from yvsai.core import owners


DEAD = 999_999_998  # not a pid on any machine that has not wrapped
DEAD2 = 999_999_997
# A live process that is not us and that we cannot signal. os.kill(1, 0) raises
# PermissionError, which _alive() reads as "it exists"
OTHER = 1
ME = os.getpid()


class _Case(unittest.TestCase):
    name = "test-resource"

    def setUp(self):
        owners.forget(self.name)
        self.addCleanup(owners.forget, self.name)


class NothingIsOwnedToStartWith(_Case):
    def test_an_unknown_resource_has_no_owner(self):
        self.assertIsNone(owners.owner(self.name))

    def test_and_no_users(self):
        self.assertEqual(owners.users(self.name), [])

    def test_releasing_something_never_claimed_says_gone(self):
        self.assertEqual(owners.release(self.name), "gone")


class StartingItMakesYouTheOwner(_Case):
    def test_claiming_records_the_starter(self):
        owners.claim(self.name, resource_pid=4242, mine=True)
        self.assertEqual(owners.owner(self.name), ME)

    def test_and_registers_you_as_a_user(self):
        owners.claim(self.name, resource_pid=4242, mine=True)
        self.assertEqual(owners.users(self.name), [ME])

    def test_the_resource_pid_is_remembered(self):
        owners.claim(self.name, resource_pid=4242, mine=True)
        self.assertEqual(owners.resource_pid(self.name), 4242)

    def test_the_only_user_letting_go_means_stop(self):
        owners.claim(self.name, resource_pid=4242, mine=True)
        self.assertEqual(owners.release(self.name), "stop")

    def test_and_the_file_is_gone_afterwards(self):
        owners.claim(self.name, resource_pid=4242, mine=True)
        owners.release(self.name)
        self.assertIsNone(owners.owner(self.name))


class ASecondUserKeepsItAlive(_Case):
    def test_the_owner_leaving_does_not_stop_it(self):
        owners.claim(self.name, resource_pid=4242, mine=True)
        owners._add_user_for_test(self.name, OTHER)
        self.assertEqual(owners.release(self.name), "still-in-use")

    def test_the_resource_file_survives(self):
        owners.claim(self.name, resource_pid=4242, mine=True)
        owners._add_user_for_test(self.name, OTHER)
        owners.release(self.name)
        self.assertEqual(owners.resource_pid(self.name), 4242)

    def test_joining_an_existing_resource_does_not_take_ownership(self):
        owners.claim(self.name, resource_pid=4242, mine=True)
        owners._set_owner_for_test(self.name, OTHER)
        owners.join(self.name)
        self.assertEqual(
            owners.owner(self.name),
            OTHER,
            "joining stole ownership from a live starter",
        )


class OwnershipMovesWhenTheStarterDies(_Case):
    """ "the only exception is if another pid is calling the server."""

    def test_a_dead_starter_hands_over_to_a_live_user(self):
        owners.claim(self.name, resource_pid=4242, mine=True)
        owners._set_owner_for_test(self.name, DEAD)
        owners.join(self.name)
        self.assertEqual(owners.owner(self.name), ME)

    def test_the_new_owner_can_then_stop_it(self):
        owners.claim(self.name, resource_pid=4242, mine=True)
        owners._set_owner_for_test(self.name, DEAD)
        owners.join(self.name)
        self.assertEqual(owners.release(self.name), "stop")

    def test_a_dead_starter_with_no_live_users_is_still_stoppable(self):
        """Every process died abruptly."""
        owners.claim(self.name, resource_pid=4242, mine=True)
        owners._set_owner_for_test(self.name, DEAD)
        owners._set_users_for_test(self.name, [DEAD, DEAD2])
        owners.join(self.name)
        self.assertEqual(owners.owner(self.name), ME)

    def test_dead_users_are_pruned_on_read(self):
        owners.claim(self.name, resource_pid=4242, mine=True)
        owners._set_users_for_test(self.name, [ME, DEAD, DEAD2])
        self.assertEqual(owners.users(self.name), [ME])


class AnAdoptedResourceIsNeverOurs(_Case):
    """The ownership model must not quietly repeal that."""

    def test_adopting_records_no_starter(self):
        owners.claim(self.name, resource_pid=4242, mine=False)
        self.assertIsNone(owners.owner(self.name))

    def test_but_it_does_record_you_as_a_user(self):
        owners.claim(self.name, resource_pid=4242, mine=False)
        self.assertEqual(owners.users(self.name), [ME])

    def test_the_last_user_leaving_does_not_stop_it(self):
        owners.claim(self.name, resource_pid=4242, mine=False)
        self.assertEqual(owners.release(self.name), "adopted")

    def test_ownership_never_transfers_to_a_user_of_an_adopted_one(self):
        owners.claim(self.name, resource_pid=4242, mine=False)
        owners.join(self.name)
        self.assertIsNone(
            owners.owner(self.name), "an adopted resource acquired an owner"
        )


class TheFileSurvivesNonsense(_Case):
    """A bad entry may not wedge the mechanism."""

    def test_a_corrupt_file_reads_as_unowned(self):
        owners.claim(self.name, resource_pid=4242, mine=True)
        owners.path_for(self.name).write_text("{not json at all")
        self.assertIsNone(owners.owner(self.name))
        self.assertEqual(owners.users(self.name), [])

    def test_a_corrupt_file_can_be_claimed_over(self):
        owners.path_for(self.name).parent.mkdir(parents=True, exist_ok=True)
        owners.path_for(self.name).write_text("[]")
        owners.claim(self.name, resource_pid=7, mine=True)
        self.assertEqual(owners.owner(self.name), ME)

    def test_a_name_with_a_slash_cannot_escape_the_directory(self):
        p = owners.path_for("../../etc/passwd")
        self.assertIn(str(owners.paths.owners_dir()), str(p.resolve().parent))


if __name__ == "__main__":
    unittest.main()
