package com.lingshu.medgov.pilot;

import org.springframework.beans.factory.config.BeanFactoryPostProcessor;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.stereotype.Controller;
import org.springframework.web.bind.annotation.GetMapping;

@Configuration
public class PilotConfiguration {
  // Acquire the same POSIX advisory lock as backup/restore before any JDBC connection is opened.
  @Bean
  static BeanFactoryPostProcessor lockBeforeDataSource() {
    return factory -> {
      if (factory.containsBeanDefinition("dataSource"))
        factory.getBeanDefinition("dataSource").setDependsOn("pilotFiles");
    };
  }
}

@Controller
class PilotSpaController {
  @GetMapping({"/workspace", "/prototype", "/prototype/{page}", "/research", "/research/**"})
  String index() {
    return "forward:/index.html";
  }
}
