Feature: Newsletter inbox
  A reader confirms a forward from their own mailbox in the Inbox of their digest.

  Scenario: Gmail's verification mail is in the inbox and in no issue
    Given a reader who forwards their newsletters from Gmail
    And a feed with new articles among their sources
    When Gmail sends its verification mail to their Cyris address
    Then within <verification limit> it is in their inbox
    When their next issue is made
    Then it shows the feed's articles, and not that mail
