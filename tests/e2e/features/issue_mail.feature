Feature: Issue mail
  A reader who gets their issues by mail reads the day's issue in their inbox.

  Scenario: A reader who gets issues by mail is mailed the day's issue
    Given a reader who gets their issues by mail
    And a feed with new articles among their sources
    When their hour comes
    Then within <on-time limit> they are mailed today's issue
    And the mail shows the feed's new articles
    And its link opens that issue
    And it says how to stop these mails
