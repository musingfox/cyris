Feature: Deleting an account
  A reader deletes their own account. Their pages close while they can still change their mind, then
  it is gone, and no one else's is touched.

  Scenario: A reader's account is paused, then gone
    Given two readers who each have an issue
    When one deletes their account with the link they are mailed
    Then each of their pages says when it will be deleted, and offers to cancel
    And they are mailed the same day
    When that day comes
    Then their issue asks them to sign in
    When they and the other reader each ask for a sign-in link
    Then only the other reader is mailed one
    And the other reader still has their issue

  Scenario: A reader who cancels the deletion reads on
    Given a reader with an issue
    And their next issue is due this hour
    When they delete their account with the link they are mailed
    And their hour comes, and a newsletter to their address
    And they cancel the deletion on the page they are shown
    Then the issue they had is open to them again, and no other was made
    When they add another feed with new articles
    And another newsletter is sent to their address
    And their hour comes
    Then within <on-time limit> the archive lists today's issue
    And it shows the added feed's articles and that newsletter, and not the first

  Scenario: A reader is reminded before their account is deleted
    Given a reader with an issue
    When they delete their account with the link they are mailed
    And it is <deletion reminder> before the day it is deleted
    Then they are mailed that day, and how to cancel, once
    When they cancel the deletion on the page they are shown
    Then the issue they had is open to them again, and no other was made
