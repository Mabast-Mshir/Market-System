"""Loyalty points arithmetic (pure). Points are whole numbers; every division floors, so a
customer is never credited a point that was not fully earned."""


def points_earned(eligible_minor: int, earn_points: int, earn_per_minor: int) -> int:
    """`earn_points` for every full `earn_per_minor` spent, floored. Nothing for <= 0."""
    if eligible_minor <= 0:
        return 0
    return eligible_minor * earn_points // earn_per_minor


def points_for_amount(amount_minor: int, redeem_points: int, redeem_value_minor: int) -> int:
    """The points a points tender of `amount_minor` costs (`redeem_points` buy
    `redeem_value_minor`). The amount must be worth a whole number of points."""
    if amount_minor <= 0 or (amount_minor * redeem_points) % redeem_value_minor:
        raise ValueError("points_amount_invalid")
    return amount_minor * redeem_points // redeem_value_minor


def points_share(
    total_points: int,
    eligible_minor: int,
    refunded_before_minor: int,
    refunding_minor: int,
    reversed_before: int,
) -> int:
    """This refund's share of `total_points`, by the money refunded out of `eligible_minor`.
    Cumulative floor: the shares of any sequence of refunds add up to the floor of the
    refunded share, so they never exceed the total and reach it when everything is back."""
    if total_points <= 0 or eligible_minor <= 0:
        return 0
    done = min(refunded_before_minor + refunding_minor, eligible_minor)
    return max(0, total_points * done // eligible_minor - reversed_before)
