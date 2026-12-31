#pragma once

#include <map>
#include <string>

bool start_web_server();
void stop_web_server();

std::string url_decode(const std::string &s);
std::map<std::string, std::string> parse_query(const std::string &query);
