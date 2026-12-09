from django import template

from assets.display import custodian_label


register = template.Library()


@register.filter
def custodian_display(user):
    return custodian_label(user, rich=True)
