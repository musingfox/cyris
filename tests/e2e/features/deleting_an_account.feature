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
