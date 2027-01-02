Feature: Daily issue
  A reader's issue comes out at the hour they chose, without their asking for it.

  Scenario: The issue is in the archive soon after the reader's hour
    Given a reader whose issues come out at this hour
    And a feed with new articles among their sources
    When the hour comes
    Then within <on-time limit> the archive lists today's issue
    And it shows the feed's new articles

  Scenario: A day with nothing new makes no issue
    Given a reader with an issue
    When their next hour comes, with nothing new since
    Then their archive lists the issue they had, and no other

  Scenario: A reader who moves their hour to later the same day gets another issue
    Given a reader whose issue of today came out an hour ago
    When they move their hour to later today
    And they add another feed with new articles
    And their hour comes
    Then within <on-time limit> the archive lists another issue of today's
    And it shows the added feed's articles, and not the earlier issue's
    And the issue they had is open to them as before

  Scenario: The hour a reader moved away from makes no issue
    Given a reader with an issue
    And their next issue is due this hour
    When they move their hour to one still to come
    And they add another feed with new articles
    And the old hour comes
    Then their archive lists the issue they had, and no other
