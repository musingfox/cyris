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

  Scenario: A reader who moves their hour to later the same day is mailed that issue too
    Given a reader who was mailed today's issue an hour ago
    When they move their hour to later today
    And they add another feed with new articles
    And their hour comes
    Then within <on-time limit> they are mailed another issue
    And it shows the added feed's articles, and not the earlier issue's
    And its link opens an issue they did not have
    And the issue they had is open to them as before
